#!/usr/bin/env python3
"""Run CPU and isolated real-model verification in disposable source copies and preserve the evidence."""

import argparse
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
QUICK = ("tests/test_time_decision.py", "tests/test_safety_admission_contract.py", "tests/test_accumulation_fixtures.py",
         "tests/test_issue_14_publish_state_version_race.py", "tests/test_telemetry_observations.py")
MAINTAINED = (
    "tests/test_time_decision.py",
    "tests/test_safety_admission_contract.py",
    "regression/seagent1",
    "tests/test_runtime_config.py",
    "tests/test_core_correctness.py",
    "tests/test_shared_services.py",
    "tests/test_slot_collection_telemetry_deferral.py",
    "tests/test_test_runtime_isolation.py",
    "tests/test_run_startup.py",
    "tests/test_internal_beta_runtime.py",
    "tests/test_single_trial.py",
    "tests/test_http_text_trial.py",
    "tests/test_admin_workspace.py",
    "tests/test_trial_feedback.py",
    "tests/test_trial_evidence.py",
    "tests/test_trial_operation_results.py",
    "tests/test_trial_draft_outcomes.py",
    "tests/test_published_control_receipts.py",
    "tests/test_trial_usage.py",
    "tests/test_trial_followup.py",
    "tests/test_leadership_trial_readiness.py",
    "tests/test_backend_request_logging.py",
    "tests/test_workspace_continuity.py",
    "tests/test_dispatch_recovery.py",
    "tests/test_issue_11_deterministic_task_id.py",
    "tests/test_failure_recovery_benchmark.py",
    "tests/test_assets_contract.py",
    "tests/test_issue_14_dialogue_validation_gate.py",
    "tests/test_blocker_priority_transitions.py",
    "tests/test_query_write_mixed_benchmark.py",
    "tests/test_ros_interop.py",
    "tests/test_ros_sensor_messages.py",
    "tests/test_ros_weak_comm.py",
    "tests/test_dashboard_bridge_only.py",
    "tests/test_robot_state_api_contract.py",
    "tests/test_telemetry_observations.py",
    "tests/test_issue_12_runtime_availability_gate.py",
    "tests/test_asr_api.py",
    "tests/test_asr_audio_validation.py",
    "tests/test_translate_api.py",
    "tests/test_environment_config_contract.py",
    "tests/test_task_patch.py",
    "tests/test_guided_intake.py",
    "tests/test_explicit_catalogue_options.py",
    "tests/test_field_basis.py",
    "tests/test_repeat_guidance.py",
    "tests/test_robot_cards.py",
    "tests/test_payload_mutation_restoration.py",
    "tests/test_robot_capability_preselection.py",
    "tests/test_robot_cascade_registry.py",
)
EXCEL_ROWS = tuple(line.split("|") for line in
                   (ROOT / "regression/seagent1/excel_20260831.txt").read_text(encoding="utf-8").splitlines())
EXCEL_TESTS = tuple(dict.fromkeys(f"tests/test_{name}.py" for *_, files in EXCEL_ROWS for name in files.split()))
MAINTAINED = tuple(dict.fromkeys((*MAINTAINED, *EXCEL_TESTS)))
ROS = (
    "mcp/tests/test_bidirectional_closed_loop.py",
    "mcp/tests/test_bridge_service.py",
    "mcp/tests/test_bridge_runtime_contract.py",
    "mcp/tests/test_dialogue_mcp_integration.py",
    "mcp/tests/test_ros_group_protocol_contract.py",
    "mcp/tests/test_rosbridge_client.py",
    "mcp/tests/test_sealien_protocol_integration.py",
)
RELOAD = ("tests/test_hot_reload.py", "tests/test_asr_hot_reload.py")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def snapshot(destination):
    """Snapshot the worktree once, including unstaged test and source edits."""
    files = set(git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split(b"\0"))
    fingerprint = sha256()
    for name in sorted(files - {b""}):
        relative = Path(os.fsdecode(name))
        source = ROOT / relative
        if not (source.exists() or source.is_symlink()):
            continue
        if source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(ROOT):
            raise ValueError(f"Cannot snapshot {relative}: expected a regular file inside the project")
        data = source.read_bytes()
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        shutil.copymode(source, target)
        fingerprint.update(name + b"\0" + sha256(data).digest())
    return fingerprint.hexdigest()


def preflight(lock, env):
    errors = []
    packages = {}
    if sys.version_info[:3] != (3, 12, 3):
        errors.append("Use the locked CPU environment with Python 3.12.3")
    for line in lock.read_text().splitlines():
        name, expected = line.split("==")
        try:
            actual = version(name)
        except PackageNotFoundError:
            actual = None
        packages[name] = actual
        if actual != expected:
            errors.append(f"{name}: expected {expected}, found {actual or 'missing'}")

    ffmpeg = shutil.which("ffmpeg", path=env["PATH"])
    ffmpeg_version = None
    if ffmpeg is None:
        errors.append("FFmpeg with the libopus encoder is required for browser WebM verification")
    else:
        try:
            ffmpeg_version = subprocess.check_output([ffmpeg, "-version"], text=True, env=env, timeout=15).splitlines()[0]
            encoders = subprocess.check_output([ffmpeg, "-hide_banner", "-encoders"], text=True, env=env, timeout=15)
            if "libopus" not in encoders.split():
                errors.append("FFmpeg is missing the libopus encoder")
        except (OSError, subprocess.SubprocessError) as error:
            errors.append(f"FFmpeg preflight failed: {error}")
    return {"python": sys.version.split()[0], "packages": packages, "ffmpeg": ffmpeg_version, "errors": errors}


def stage_environment(directory, path):
    for name in ("home", "tmp"):
        (directory / name).mkdir()
    return {
        "PATH": path,
        "HOME": str(directory / "home"),
        "TMPDIR": str(directory / "tmp"),
        "LC_ALL": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "PYTHONHASHSEED": "0",
        "PYTHONUNBUFFERED": "1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "DISABLE_HOT_RELOAD": "1",
        "CUDA_VISIBLE_DEVICES": "",
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "ENABLE_MCP": "0",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_OFFLINE": "1",
        "SEAGENT_LOG_DIR": str(directory / "logs"),
        "SEAGENT_TEST_RESULT_DIR": str(directory / "results"),
    }


def pytest_command(evidence, directory, cases):
    return [
        "-m", "pytest", "-q", "-ra", "--junitxml", str(evidence / "junit.xml"),
        "--basetemp", str(directory / "pytest"), *cases,
    ]


def run_stage(name, command, cwd, env, evidence, timeout):
    start = time.monotonic()
    print(f"Running {name}. Log: {evidence / 'stage.log'}", flush=True)
    timed_out = False
    with (evidence / "stage.log").open("w") as log:
        with subprocess.Popen(
            [sys.executable, *command], cwd=cwd, env=env, stdout=log,
            stderr=subprocess.STDOUT, start_new_session=True,
        ) as process:
            try:
                status = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                log.write(f"\n{name} exceeded the {timeout}s stage limit.\n")
                log.flush()
                status = 124
            finally:
                # Reap this stage's remaining children, including on timeout or Ctrl+C.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    print(f"{name} exit {status}", flush=True)
    return {"command": command, "exit_code": status, "timed_out": timed_out,
            "seconds": round(time.monotonic() - start, 2)}


def report_to(output, report):
    (output / "pipeline.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("gate", "human", "full", "quick", "browser", "real-model", "release"), default="gate")
    parser.add_argument("--output", type=Path, help="new, empty run directory outside the checkout")
    parser.add_argument("--timeout", type=int, help="per-stage timeout in seconds")
    args = parser.parse_args()
    if args.timeout is not None and args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.output is None:
        output = Path(tempfile.mkdtemp(prefix="seagent1-evidence-"))
    else:
        output = args.output.resolve()
        if output.is_relative_to(ROOT):
            parser.error("--output must be outside the checkout")
        try:
            output.mkdir(parents=True)
        except FileExistsError:
            parser.error("--output must be a new directory")

    if args.suite in {"browser", "real-model", "release"}:
        from trial_verification import run
        return run(args.suite, output, args.timeout or 7200, report_to)
    timeout = args.timeout or (2400 if args.suite == "full" else 480)
    path = str(Path(sys.executable).parent) + os.pathsep + os.defpath + os.pathsep + os.environ.get("PATH", "")
    print(f"CPU verification evidence: {output}", flush=True)
    with tempfile.TemporaryDirectory(prefix="seagent1-pipeline-") as temporary:
        scratch = Path(temporary)
        seed = scratch / "source"
        report = {
            "suite": args.suite,
            "commit": git("rev-parse", "HEAD").decode().strip(),
            "dirty": bool(git("status", "--porcelain")),
            "snapshot_sha256": snapshot(seed),
            "stages": {},
        }
        preflight_dir = scratch / "preflight"
        preflight_dir.mkdir()
        report["preflight"] = preflight(seed / "requirements/test-cpu.lock", stage_environment(preflight_dir, path))
        report_to(output, report)
        if report["preflight"]["errors"]:
            print("\n".join(report["preflight"]["errors"]), file=sys.stderr)
            return 2

        stages = ("human", "compile", "maintained", "reload", "ros", "admission") if args.suite == "gate" else (args.suite,)
        for name in stages:
            directory = scratch / name
            cwd = directory / "project"
            shutil.copytree(seed, cwd)
            env = stage_environment(directory, path)
            evidence = output / name
            evidence.mkdir()
            if name == "compile":
                command = ["-m", "compileall", "-q", "backend_logging.py", "run.py",
                           "web_backend.py", "dashboard_server.py", "internal_beta.py", "src", "mcp", "scripts", "regression/seagent1"]
            elif name == "admission":
                command = ["regression/seagent1/run_suite.py", "--suite", "full", "--layer", "admission",
                           "--output", str(evidence / "admission.json")]
            else:
                cases = {"human": ("tests", "regression/seagent1", "--check-human-reports", "-m", "human_report"),
                         "quick": QUICK, "maintained": MAINTAINED, "reload": RELOAD, "ros": ROS, "full": ()}[name]
                command = pytest_command(evidence, directory, cases)
            report["stages"][name] = run_stage(name, command, cwd, env, evidence, timeout)
            report_to(output, report)
            if name == "human" and report["stages"][name]["exit_code"]:
                break
    return int(any(stage["exit_code"] for stage in report["stages"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
