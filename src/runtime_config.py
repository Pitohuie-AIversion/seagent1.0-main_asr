"""Resolve the local model paths and run an offline startup preflight."""

import argparse
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import sys

import yaml


PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_LLM_PATH = "/root/autodl-tmp/model/Qwen3.5-9B"
CPU_PACKAGES = ("Flask", "PyYAML", "networkx", "numpy", "cn2an", "dateparser")
GPU_PACKAGES = ("torch", "vllm", "xgrammar", "transformers", "qwen-asr", "accelerate", "librosa", "soundfile")


def llm_model_path() -> Path:
    path = Path(os.environ.get("SEAGENT_LLM_MODEL_PATH") or DEFAULT_LLM_PATH).expanduser()
    return path if path.is_absolute() else PROJECT_DIR / path


def load_asr_config(config_dir: Path) -> tuple[dict, Path]:
    config_file = config_dir / "asr.yaml"
    config = {}
    if config_file.is_file():
        config = yaml.safe_load(config_file.read_text()) or {}
        if not isinstance(config, dict):
            raise ValueError(f"{config_file} must contain a configuration mapping")
    configured_path = os.environ.get("SEAGENT_ASR_MODEL_PATH") or config.get("model_path") or "model/Qwen3-ASR-0.6B"
    path = Path(configured_path).expanduser()
    return config, path if path.is_absolute() else config_dir.parent / path


def model_manifest(path: Path, required_files: tuple[str, ...]) -> dict:
    missing = [name for name in required_files if not (path / name).is_file()]
    files = {name: sha256((path / name).read_bytes()).hexdigest() for name in required_files if name not in missing}
    root = path.resolve()
    index = path / "model.safetensors.index.json"
    if index.is_file():
        index_data = index.read_bytes()
        weight_map = json.loads(index_data)["weight_map"]
        if not isinstance(weight_map, dict):
            raise ValueError(f"{index} must contain a weight_map mapping")
        shards = set(weight_map.values())
        if not shards:
            missing.append("weight shards in model.safetensors.index.json")
        missing.extend(sorted(name for name in shards if not (path / name).is_file()))
        files[index.name] = sha256(index_data).hexdigest()
    elif not any((*path.glob("*.safetensors"), *path.glob("pytorch_model*.bin"))):
        missing.append("model weights")
    return {"path": str(root), "config_sha256": files, "missing": missing}


def inspect_runtime(profile: str) -> dict:
    packages = {}
    errors = []
    for name in CPU_PACKAGES + (GPU_PACKAGES if profile == "gpu" else ()):
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = None
            errors.append(f"Missing Python package: {name}")
    report = {"profile": profile, "python": sys.version.split()[0], "packages": packages, "errors": errors}
    if profile == "gpu":
        manifests = {}
        try:
            _, asr_path = load_asr_config(PROJECT_DIR / "config")
            for name, path, required in (
                ("llm", llm_model_path(), ("config.json", "tokenizer_config.json")),
                ("asr", asr_path, ("config.json", "preprocessor_config.json")),
            ):
                manifests[name] = model_manifest(path, required)
                if manifests[name]["missing"]:
                    errors.append(f"Incomplete {name} model at {path}: {', '.join(manifests[name]['missing'])}")
        except (OSError, TypeError, KeyError, ValueError, yaml.YAMLError) as error:
            errors.append(f"Cannot read local model configuration: {error}")
        report["models"] = manifests
        if packages["torch"] is not None:
            try:
                import torch

                available = torch.cuda.is_available()
                report["cuda"] = {"build": torch.version.cuda, "visible_devices": torch.cuda.device_count()}
                if not available:
                    errors.append("PyTorch cannot see a CUDA device")
            except (ImportError, OSError, RuntimeError) as error:
                errors.append(f"Cannot initialize PyTorch: {error}")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("cpu", "gpu"), required=True)
    args = parser.parse_args()
    report = inspect_runtime(args.profile)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
