"""Local model configuration and preflight contain no model downloads."""

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.runtime_config import inspect_runtime, llm_model_path, load_asr_config, model_manifest


class RuntimeConfigTest(unittest.TestCase):
    def test_configured_paths_and_environment_overrides(self):
        with TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
            root = Path(temp)
            config_dir = root / "config"
            config_dir.mkdir()
            (config_dir / "asr.yaml").write_text("model_path: models/asr\nlanguage: English\n")
            config, path = load_asr_config(config_dir)
            self.assertEqual(config["language"], "English")
            self.assertEqual(path, root / "models/asr")

            with patch.dict(os.environ, {
                "SEAGENT_LLM_MODEL_PATH": str(root / "llm"),
                "SEAGENT_ASR_MODEL_PATH": str(root / "asr"),
            }):
                self.assertEqual(llm_model_path(), root / "llm")
                self.assertEqual(load_asr_config(config_dir)[1], root / "asr")

    def test_model_manifest_detects_a_missing_shard(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config.json").write_text("{}")
            (root / "model.safetensors.index.json").write_text(json.dumps({
                "weight_map": {"weights": "model-00001.safetensors"},
            }))

            manifest = model_manifest(root, ("config.json", "tokenizer_config.json"))
            self.assertEqual(manifest["missing"], ["tokenizer_config.json", "model-00001.safetensors"])
            self.assertEqual(manifest["config_sha256"]["config.json"], sha256(b"{}").hexdigest())

            (root / "tokenizer_config.json").write_text("{}")
            (root / "model-00001.safetensors").touch()
            self.assertEqual(model_manifest(root, ("config.json", "tokenizer_config.json"))["missing"], [])

    def test_cpu_preflight_does_not_resolve_gpu_packages(self):
        report = inspect_runtime("cpu")
        self.assertEqual(report["errors"], [])
        self.assertIn("networkx", report["packages"])
        self.assertNotIn("torch", report["packages"])
        self.assertNotIn("models", report)
