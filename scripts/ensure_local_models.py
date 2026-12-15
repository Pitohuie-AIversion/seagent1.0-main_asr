#!/usr/bin/env python3
"""Reuse or start the model services installed on the SEAgent host."""

import argparse
from contextlib import contextmanager
import fcntl
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import logging
import os
from pathlib import Path
import signal
import socket
import subprocess
from tempfile import NamedTemporaryFile
import time
from urllib.parse import urlsplit


LOGGER = logging.getLogger(__name__)


QWEN_URL = "http://127.0.0.1:8000/v1"
QWEN_ID = "Qwen4-35B-A3B-UD-Q4_K_XL"
ASR_URL = "http://127.0.0.1:8001/v1"
ASR_ID = "Qwen/Qwen3-ASR-0.6B"
SERVICES = {
    "qwen4": (QWEN_URL, QWEN_ID, "qwen4-35b-a3b-gguf", "server"),
    "asr": (ASR_URL, ASR_ID, "qwen3-asr-0.6b", "vllm"),
}


def model_ready(base_url, model, api_key=None):
    url = urlsplit(base_url.rstrip("/"))
    if url.scheme not in ("http", "https") or not url.hostname or url.username or url.query or url.fragment:
        raise RuntimeError("Model URL must be an HTTP(S) API base without credentials, query or fragment")
    path = url.path if url.path.endswith("/v1") else url.path + "/v1"
    connection_type = HTTPSConnection if url.scheme == "https" else HTTPConnection
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        for endpoint in (path[:-3] + "/health", path + "/models"):
            with_connection = connection_type(url.hostname, url.port, timeout=2)
            try:
                with_connection.request("GET", endpoint, headers=headers)
                response = with_connection.getresponse()
                if response.status != 200:
                    return False
                if endpoint.endswith("/models"):
                    data = json.load(response)
                    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                        raise RuntimeError(f"Unexpected model list at {base_url}")
                    if not any(isinstance(item, dict) and item.get("id") == model for item in data["data"]):
                        raise RuntimeError(f"{base_url} is serving a different model. Expected {model}.")
            finally:
                with_connection.close()
    except (OSError, HTTPException, ValueError):
        return False
    return True


@contextmanager
def startup_lock(path):
    with path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def configured_command(service, home, state):
    if service == "qwen4":
        quant = home / "models/Qwen4-35B-A3B-GGUF/UD-Q4_K_XL"
        model = quant / f"{QWEN_ID}-00001-of-00002.gguf"
        embedding = quant / f"{QWEN_ID}-00002-of-00002.gguf"
        require_files(model, embedding, state / "llama-server.path", state / "llama-server.library-path")
        server = Path((state / "llama-server.path").read_text().strip())
        require_files(server)
        env = {"LD_LIBRARY_PATH": (state / "llama-server.library-path").read_text().strip()}
        args = [
            str(server), "--model", str(model), "--alias", QWEN_ID, "--host", "127.0.0.1", "--port", "8000",
            "--ctx-size", "32768", "--parallel", "1", "--cache-type-k", "q8_0", "--cache-type-v", "q8_0",
            "--n-gpu-layers", "999", "--flash-attn", "on", "--fit", "off", "--batch-size", "1024",
            "--ubatch-size", "256", "--load-mode", "mmap", "--lazy-mode", "on", "--override-tensor",
            "per_layer_token_embd=CPU", "--spec-type", "draft-mtp", "--spec-draft-n-max", "2", "--jinja",
        ]
    else:
        model = home / "models/Qwen3-ASR-0.6B"
        vllm = home / ".venvs/seagent1.0/bin/vllm"
        require_files(vllm, model / "config.json", model / "model.safetensors", model / "preprocessor_config.json")
        env = {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
        args = [
            str(vllm), "serve", str(model), "--host", "127.0.0.1", "--port", "8001",
            "--served-model-name", ASR_ID, "--dtype", "bfloat16", "--gpu-memory-utilization", "0.20",
            "--max-model-len", "4096", "--max-num-seqs", "4", "--enforce-eager",
        ]
    return args, env, model


def require_files(*paths):
    if missing := [str(path) for path in paths if not path.is_file() or not path.stat().st_size]:
        raise RuntimeError("Missing local model runtime files: " + ", ".join(missing))


def known_process(pid_file, model):
    try:
        pid = int(pid_file.read_text())
        args = (Path("/proc") / str(pid) / "cmdline").read_bytes().split(b"\0")
        return os.fsencode(model) in args
    except (OSError, ValueError):
        return False


def port_in_use(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except ConnectionRefusedError:
        return False



def _write_pid(pid_file, process):
    with NamedTemporaryFile("w", dir=pid_file.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(f"{process.pid}\n")
            handle.flush()
            temporary.replace(pid_file)
        finally:
            temporary.unlink(missing_ok=True)


def _model_exit_status(process):
    # Keep the child unreaped until cleanup so its session ID cannot be reused.
    result = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    if result is None:
        return None
    return result.si_status if result.si_code == os.CLD_EXITED else -result.si_status


def _stop_spawned_process(process, pid_file):
    # Popen created this session in this startup attempt.
    status = _model_exit_status(process)
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + 5
    while status is None and time.monotonic() < deadline:
        time.sleep(0.05)
        status = _model_exit_status(process)
    # A worker can outlive the session leader and ignore SIGTERM.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=5)

    # The startup lock is held. Keep a PID entry belonging to any other process.
    if pid_file.exists() and pid_file.read_text() == f"{process.pid}\n":
        pid_file.unlink(missing_ok=True)


def ensure_service(service, base_url=None, model=None, api_key=None, *, timeout=150):
    default_url, default_id, state_name, process_name = SERVICES[service]
    base_url, model = (base_url or default_url).rstrip("/"), model or default_id
    if model_ready(base_url, model, api_key):
        return "reused"
    if (base_url, model) != (default_url, default_id):
        raise RuntimeError(f"Configured model {model} is unavailable at {base_url}")
    state = Path.home() / ".local/state" / state_name
    state.mkdir(parents=True, exist_ok=True)
    pid_file = state / f"{process_name}.pid"
    log_file = state / f"{process_name}.autostart.log"
    process = None
    with startup_lock(state / "service.lock"):
        if model_ready(base_url, model, api_key):
            return "reused"
        try:
            if not port_in_use(urlsplit(base_url).port):
                args, env, model_path = configured_command(service, Path.home(), state)
                if not known_process(pid_file, model_path):
                    with log_file.open("ab") as log:
                        process = subprocess.Popen(
                            args, env={**os.environ, **env}, stdin=subprocess.DEVNULL,
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                        )
                    _write_pid(pid_file, process)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if model_ready(base_url, model, api_key):
                    return "started" if process is not None else "reused"
                if process is not None and (status := _model_exit_status(process)) is not None:
                    raise RuntimeError(f"{model} exited with status {status}. See {log_file}")
                time.sleep(1)
            raise RuntimeError(f"{model} did not become ready at {base_url}. See {log_file} or the active service log.")
        except BaseException:
            if process is not None:
                try:
                    _stop_spawned_process(process, pid_file)
                except (OSError, subprocess.TimeoutExpired):
                    LOGGER.exception("Could not clean up failed startup for %s (PID %s)", model, process.pid)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=SERVICES)
    parser.add_argument("--url")
    parser.add_argument("--model")
    args = parser.parse_args()
    try:
        state = ensure_service(args.service, args.url, args.model, os.environ.get("SEAGENT_MODEL_API_KEY"))
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"{args.service}: {state}")


if __name__ == "__main__":
    main()
