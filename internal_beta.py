"""Run an isolated SEAgent instance with existing models and an embedded simulator."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import logging
import os
from pathlib import Path
import shutil
from threading import Event, Lock, Thread
import time

CONFIG = Path(__file__).resolve().parent / "config"


@contextmanager
def isolated_runtime(root: Path):
    root = root.absolute()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.resolve() != root or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("The beta runtime must be a private, owned directory without symlinks")
    lock = root / ".seagent-beta"
    if not lock.is_file() and any(root.iterdir()):
        raise ValueError("Choose a new directory or an existing SEAgent beta runtime")
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "wb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        paths = {
            "SEAGENT_RESULT_DIR": root / "result",
            "SEAGENT_TASK_DIR": root / "result" / "task",
            "SEAGENT_HISTORY_DIR": root / "result" / "history",
            "SEAGENT_ROS2_ID_DIR": root / "result",
            "SEAGENT_STATE_FILE": root / "state.yaml",
            "SEAGENT_ROS2_RUNTIME_CONFIG": root / "ros2_runtime.yaml",
            "SEAGENT_LOG_DIR": root / "log",
        }
        for path in paths.values():
            if path.resolve() != path:
                raise ValueError(f"Symlinks are forbidden in beta data paths: {path}")
        for file in ("state.yaml", "ros2_runtime.yaml"):
            if not (root / file).exists():
                shutil.copyfile(CONFIG / file, root / file)
        settings = {name: str(path) for name, path in paths.items()}
        settings.update(DISABLE_HOT_RELOAD="1", ENABLE_MCP="1", SEAGENT_LOG_TASK_FIELDS="0")
        previous = {name: os.environ.get(name) for name in settings}
        os.environ.update(settings)
        try:
            yield
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


def simulator_observer(bridge, state_info, *, sample_lock=None):
    """Sample the configured synthetic fleet while the local simulator is reporting."""
    import yaml

    from src.simulated_time import get_current_datetime
    from src.telemetry_observations import GROUP_FIELDS, REQUIRED_FIELDS

    robots = yaml.safe_load((CONFIG / "state.yaml").read_text(encoding="utf-8"))["robots"]

    lock = sample_lock if sample_lock is not None else Lock()

    def sample():
        if not bridge.runtime_snapshot()["telemetry_fresh"]:
            return
        with lock:
            observed_at = get_current_datetime().isoformat()
            for robot, state in robots.items():
                for group, fields in GROUP_FIELDS.items():
                    values = {field: state[field] for field in sorted(fields & state.keys())}
                    if REQUIRED_FIELDS[group] <= values.keys():
                        state_info.set_status(robot, values, observation={
                            "group": group, "observed_at": observed_at, "source": "internal_beta_simulator",
                        })

    return sample


@contextmanager
def observation_worker(sample):
    stopped = Event()

    def poll():
        while not stopped.wait(60):
            try:
                sample()
            except (OSError, ValueError, RuntimeError):
                logging.exception("Could not refresh beta simulator observations")

    sample()
    thread = Thread(target=poll, name="beta-simulation-observations", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join()



def create_runtime(*, text_only=False):
    """Call after isolated_runtime has configured the process, before importing Flask."""
    import run

    run.app.config["INTERNAL_BETA"] = True
    run.app.config["BETA_SAMPLE_LOCK"] = Lock()
    run.get_simulated_time().start()
    kb = run.start_shared_models(reuse_only=True, enable_asr=not text_only)
    run._init_mcp_service_if_requested(kb, strict_mock=True)
    bridge = run.web_backend.get_mcp_bridge()
    deadline = time.monotonic() + 5
    while bridge.is_healthy() and time.monotonic() < deadline:
        if bridge.runtime_snapshot()["telemetry_fresh"]:
            return run
        time.sleep(0.1)
    bridge.stop()
    run._mock_rosbridge_srv.stop()
    raise RuntimeError("The embedded ROS simulator did not provide fresh telemetry")


def serve_runtime(run, root: Path, port: int, supervisor_fd: int | None):
    from werkzeug.serving import make_server

    server = make_server("127.0.0.1", port, run.app, threaded=True)
    if supervisor_fd is not None:
        def stop_when_supervisor_exits():
            with os.fdopen(supervisor_fd, "rb") as control:
                control.read(1)
            server.shutdown()

        Thread(target=stop_when_supervisor_exits, name="trial-supervisor", daemon=True).start()
        ready = root / ".web-ready.json"
        temporary = ready.with_suffix(".tmp")
        temporary.write_text(json.dumps({
            "port": server.server_port,
            "pid": os.getpid(),
            "asr_available": run.web_backend.asr_available(),
        }), encoding="utf-8")
        temporary.replace(ready)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18890)
    parser.add_argument("--supervisor-fd", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--text-only", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    with isolated_runtime(args.data_root):
        from backend_logging import setup_backend_logging

        setup_backend_logging()
        run = create_runtime(text_only=args.text_only)
        try:
            sample = simulator_observer(run.web_backend.get_mcp_bridge(), run.web_backend._shared_kb.state_info,
                                        sample_lock=run.app.config["BETA_SAMPLE_LOCK"])
            with observation_worker(sample), run.review_event_worker(run.web_backend.scan_due_review_events):
                serve_runtime(run, args.data_root, args.port, args.supervisor_fd)
        finally:
            run.web_backend.get_mcp_bridge().stop()
            run._mock_rosbridge_srv.stop()


if __name__ == "__main__":
    main()
