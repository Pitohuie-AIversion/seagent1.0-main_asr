"""Launch or check one deployment. Keep mode, credentials and data outside the release."""
import argparse
import base64
import json
import os
from pathlib import Path
import ssl
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def entry(base, cert):
    mode_file = base / "entry-mode"
    mode = mode_file.read_text().strip() if mode_file.exists() else "https"
    if mode == "https":
        return mode, base / "admin.token", ["--tls-cert", str(cert / "server.crt"),
                                             "--tls-key", str(cert / "server.key")]
    if mode == "http-text-only":
        return "http", base / "admin-http.token", ["--http-text-only"]
    raise SystemExit("Unknown entry-mode. Use https or http-text-only.")


def check(base_url, token, cert, *, idle=False):
    handlers = [ProxyHandler({}), NoRedirect()]
    if base_url.startswith("https://"):
        handlers.append(HTTPSHandler(context=ssl.create_default_context(cafile=str(cert / "seagent-trial-ca.pem"))))
    client = build_opener(*handlers)
    auth = base64.b64encode(("admin:" + token).encode()).decode()

    def get(url, *, admin=False, expected=200):
        req = Request(url, headers={"Authorization": "Basic " + auth} if admin else {})
        try:
            response = client.open(req, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            if response.status != expected:
                raise SystemExit(f"{url}: expected {expected}, got {response.status}")
            return response.read()

    get(base_url + "/")
    get(base_url + "/trial/device-check")
    get(base_url + "/manage", expected=401)
    get(base_url + "/manage", admin=True)
    trial = json.loads(get(base_url + "/manage/trial", admin=True))["trial"]
    status = trial["status"] if trial else "none"
    print(base_url, "trial", status)
    if idle and status not in {"none", "ended", "expired"}:
        raise SystemExit("Entry is busy. Do not restart or upgrade.")
    if not idle:
        for port in ([8000] if base_url.startswith("http://") else [8000, 8001]):
            models = json.loads(get(f"http://127.0.0.1:{port}/v1/models"))["data"]
            if not models:
                raise SystemExit(f"No model on port {port}")
            print(port, [model["id"] for model in models])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "health", "idle"))
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--bind", default="192.168.30.12")
    parser.add_argument("--port", default=18444, type=int)
    parser.add_argument("--cert-dir", type=Path)
    args = parser.parse_args()
    base = args.base.resolve()
    cert = args.cert_dir.resolve() if args.cert_dir else base.parent / "seagent1.0-trial-https-18443"
    scheme, credentials, options = entry(base, cert)
    if credentials.is_symlink() or credentials.stat().st_mode & 0o077:
        raise SystemExit("Protect the administrator token file with mode 0600.")
    token = credentials.read_text().strip()
    if len(token) < 16:
        raise SystemExit("Missing or invalid administrator token")
    if scheme == "http" and (base / "admin.token").exists() and token == (base / "admin.token").read_text().strip():
        raise SystemExit("HTTP requires an independent temporary token.")
    if args.action != "start":
        check(f"{scheme}://{args.bind}:{args.port}", token, cert, idle=args.action == "idle")
        return
    os.chdir(Path(__file__).resolve().parents[1])
    os.environ.update(SEAGENT_TRIAL_ADMIN_TOKEN=token,
                      SEAGENT_RELEASE_COMMIT=(base / "revision").read_text().strip(),
                      PYTHONPATH=str(base / "deps"))
    os.execv(sys.executable, [sys.executable, "single_trial.py", "--data-root", str(base / "rounds"),
                              "--bind", args.bind, "--port", str(args.port), *options])


if __name__ == "__main__":
    main()
