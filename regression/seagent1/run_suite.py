"""Run the versioned SEAgent 1.0 regression suite in an isolated checkout."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from checks import validate_expectations

SUITE = Path(__file__).resolve().parent
LAYERS = ("admission", "intake", "e2e")
SUPPLEMENTS = {
    "variants": "intake_variants_v1.yaml",
    "q1-q4": "q1_q4_v1.yaml",
    "task-contracts": "task_contracts_v1.yaml",
}


def read_cases(path):
    content = path.read_bytes()
    dataset = yaml.safe_load(content)
    if (not isinstance(dataset, dict) or dataset.get("schema_version") != 1
            or not isinstance(dataset.get("cases"), list)):
        raise ValueError(f"{path} must contain schema_version: 1 and a cases list")
    fingerprints = [content]
    for case in dataset["cases"]:
        for step in case["steps"]:
            if "audio" in step:
                audio = (path.parent / step["audio"]).resolve()
                fingerprints.append(hashlib.sha256(audio.read_bytes()).digest())
                step["audio"] = str(audio)
    return dataset, fingerprints


def load_dataset(case_files=(), include_base=False):
    dataset, fingerprints = read_cases(SUITE / "cases.yaml")
    if case_files and not include_base:
        dataset["cases"] = []
    for path in case_files:
        supplement, supplement_fingerprints = read_cases(path)
        dataset["cases"].extend(supplement["cases"])
        fingerprints.extend(supplement_fingerprints)
    return dataset, b"\0".join(fingerprints)


def select_cases(dataset, layer, ids, parser):
    cases = dataset["cases"]
    by_id = {case["id"]: case for case in cases}
    if len(by_id) != len(cases):
        parser.error("duplicate case IDs")
    unknown = set(ids or ()) - by_id.keys()
    if unknown:
        parser.error(f"unknown case IDs: {', '.join(sorted(unknown))}")
    chosen = [case for case in cases if (not ids or case["id"] in ids)
              and (layer in (None, "all") or case["layer"] == layer)]
    if not chosen or (ids and len(chosen) != len(set(ids))):
        parser.error("selected case IDs do not match the requested layer")
    return chosen


def prepare_source(source, destination):
    for name in ("src", "config", "frontend", "mcp", "scripts"):
        if name == "scripts" and not (source / name).is_dir():
            continue  # historical baseline before scripts/ was added
        shutil.copytree(source / name, destination / name,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("run.py", "web_backend.py", "session.py", "backend_logging.py"):
        shutil.copy2(source / name, destination / name)
    startup = destination / "run.py"
    text = startup.read_text()
    # Only the disposable 8/31 startup contains these import-time cleanup calls.
    text = text.replace("\ncleanup_port(PORT)\n", "\n")
    text = text.replace('    os.system("pkill -f VLLM::EngineCore 2>/dev/null")', "    pass")
    text = text.replace("setup_backend_logging()", 'setup_backend_logging(log_dir=os.environ["SEAGENT_REGRESSION_LOG_DIR"])')
    startup.write_text(text)


def source_metadata(source, dataset):
    head = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=False)
    diff = subprocess.run(["git", "-C", str(source), "status", "--porcelain", "--",
                           "src", "config", "mcp", "frontend", "scripts", "run.py", "web_backend.py",
                           "session.py", "backend_logging.py"], capture_output=True, text=True, check=False)
    return {"commit": head.stdout.strip() or None,
            "runtime_dirty": bool(diff.stdout.strip()) if diff.returncode == 0 else None,
            "dataset_sha256": hashlib.sha256(dataset).hexdigest()}


def reference_statuses(source, cases, reference):
    if reference.get("complete") is False:
        raise ValueError("reference is an incomplete run")
    if reference["source"]["dataset_sha256"] != source["dataset_sha256"]:
        raise ValueError("reference uses a different dataset revision")
    old = {row["id"]: row["status"] for row in reference["cases"]}
    missing = [row["id"] for row in cases if row["id"] not in old]
    if missing:
        raise ValueError(f"reference is missing cases: {', '.join(missing)}")
    return old


def compare(report, reference):
    old = reference_statuses(report["source"], report["cases"], reference)
    return {
        "regressions": [row["id"] for row in report["cases"]
                        if old[row["id"]] == "pass" and row["status"] != "pass"],
        "recoveries": [row["id"] for row in report["cases"]
                       if old[row["id"]] != "pass" and row["status"] == "pass"],
        "prior_failures": [row["id"] for row in report["cases"]
                           if old[row["id"]] != "pass" and row["status"] != "pass"],
    }


def execute(source, plan, output):
    environment = dict(os.environ)
    environment.pop("OFFLINE_MOCK", None)
    environment.pop("SEAGENT_OFFLINE_MOCK", None)
    environment.pop("SEAGENT_TASK_DIR", None)
    environment.pop("SEAGENT_HISTORY_DIR", None)
    for key in ("SEAGENT_STATE_DIR", "SEAGENT_STATE_FILE"):
        environment.pop(key, None)
    for key in ("SEAGENT_LLM_MODEL_PATH", "SEAGENT_ASR_MODEL_PATH"):
        if environment.get(key):
            path = Path(environment[key]).expanduser()
            environment[key] = str(path if path.is_absolute() else source / path)
    environment.update(ENABLE_MCP="0", TRANSFORMERS_OFFLINE="1", HF_HUB_OFFLINE="1",
                       PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory(prefix="seagent1-regression-") as temporary:
        root = Path(temporary)
        runtime = root / "runtime"
        runtime.mkdir()
        prepare_source(source, runtime)
        environment.update(PYTHONPATH=str(runtime), SEAGENT_RESULT_DIR=str(root / "result"),
                           SEAGENT_REGRESSION_LOG_DIR=str(root / "backend-logs"))
        plan_path = root / "plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False))
        log_path = output.with_suffix(".log")
        print(f"Running {len(plan['cases'])} cases. Live log: {log_path}", flush=True)
        with log_path.open("x") as log:
            process = subprocess.run([sys.executable, "-u", str(SUITE / "worker.py"), str(plan_path), str(output)],
                                     cwd=runtime, env=environment, stdout=log, stderr=subprocess.STDOUT)
    if process.returncode != 0:
        print(f"Runner error (exit {process.returncode}). See {log_path}", file=sys.stderr)
        return None
    return json.loads(output.read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SUITE.parents[1], help="SEAgent 1.0 checkout to run")
    groups = parser.add_mutually_exclusive_group()
    groups.add_argument("--suite", choices=("base", *SUPPLEMENTS, "full"), help="select a versioned case group")
    groups.add_argument("--cases-file", type=Path,
                        help="use an alternate YAML case list with the standard clock and fixtures")
    parser.add_argument("--layer", choices=(*LAYERS, "all"),
                        help="defaults to admission, or all cases in the selected alternate list")
    parser.add_argument("--id", nargs="+", help="select exact case IDs")
    parser.add_argument("--list", action="store_true", help="list cases without loading the application")
    parser.add_argument("--output", type=Path, help="path to a new .json report")
    parser.add_argument("--against", type=Path, help="fail only for regressions against an earlier report")
    args = parser.parse_args()
    case_files = []
    if args.cases_file:
        case_files = [args.cases_file]
    elif args.suite == "full":
        case_files = [SUITE / filename for filename in SUPPLEMENTS.values()]
    elif args.suite in SUPPLEMENTS:
        case_files = [SUITE / SUPPLEMENTS[args.suite]]
    try:
        dataset, data = load_dataset(case_files, include_base=args.suite == "full")
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        parser.error(f"cannot read case data: {error}")
    selected_layer = args.layer or (None if args.id or args.list or args.cases_file or args.suite else "admission")
    cases = select_cases(dataset, selected_layer, args.id, parser)
    try:
        validate_expectations(cases)
    except (KeyError, TypeError, ValueError) as error:
        parser.error(f"invalid case expectations: {error}")
    if args.list:
        for case in cases:
            print(case["id"], case["layer"], case["title"])
        return 0
    if args.output is None:
        parser.error("--output is required when running cases")
    output = args.output.resolve()
    if output.suffix != ".json" or output.exists() or output.with_suffix(".log").exists():
        parser.error("--output must name a new .json file with no existing sibling .log")
    output.parent.mkdir(parents=True, exist_ok=True)
    source = args.source.resolve()
    metadata = source_metadata(source, data)
    reference = None
    if args.against:
        try:
            reference = json.loads(args.against.read_text())
            reference_statuses(metadata, cases, reference)
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.error(f"invalid reference: {error}")
    result = execute(source, {**dataset, "cases": cases, "source": metadata}, output)
    if result is None:
        return 2
    if reference is not None:
        result["comparison"] = compare(result, reference)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    for row in result["cases"]:
        print(row["status"].upper(), row["id"], "; ".join(row["failures"]))
    print(json.dumps(result["counts"], ensure_ascii=False))
    if reference is not None:
        print(json.dumps(result["comparison"], ensure_ascii=False))
        return int(bool(result["comparison"]["regressions"]))
    return int(any(row["status"] != "pass" for row in result["cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
