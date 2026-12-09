"""HTTP inference transport for SEAgent's shared chat and ASR services."""

from http.client import HTTPConnection, HTTPSConnection
import json
from urllib.parse import urlsplit


class ModelHTTPError(RuntimeError):
    def __init__(self, status, path):
        self.status = status
        super().__init__(f"Model request to {path} returned HTTP {status}")


class ModelHTTP:
    def __init__(self, base_url, model, api_key=None, timeout=120):
        url = urlsplit(base_url.rstrip("/"))
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.query or url.fragment:
            raise ValueError("Model URL must be an HTTP(S) API base without credentials, query or fragment")
        self.connection = HTTPSConnection if url.scheme == "https" else HTTPConnection
        self.host, self.port = url.hostname, url.port
        self.api_path = url.path if url.path.endswith("/v1") else url.path + "/v1"
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def post(self, endpoint, body, content_type):
        headers = {"Content-Type": content_type, "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        connection = self.connection(self.host, self.port, timeout=self.timeout)
        path = self.api_path + endpoint
        try:
            connection.request("POST", path, body=body, headers=headers)
            response = connection.getresponse()
            if response.status != 200:
                raise ModelHTTPError(response.status, path)
            return json.load(response)
        finally:
            connection.close()

    def complete(self, messages, options, response_schema):
        payload = {
            "model": self.model, "messages": messages, "temperature": options.temperature,
            "max_tokens": options.max_tokens, "stop": list(options.stop),
            "chat_template_kwargs": {"enable_thinking": options.enable_thinking},
        }
        if options.response_mode == "json":
            if response_schema is None:
                payload["response_format"] = {"type": "json_object"}
            else:
                payload["response_format"] = {
                    "type": "json_schema", "json_schema": {"name": "seagent_response", "schema": response_schema},
                }
        answer = self.post("/chat/completions", json.dumps(payload).encode(), "application/json")
        try:
            text = answer["choices"][0]["message"]["content"]
        except (IndexError, KeyError, TypeError) as exc:
            raise RuntimeError("Model returned no chat completion") from exc
        if not isinstance(text, str):
            raise RuntimeError("Model did not return text")
        return text.strip()
