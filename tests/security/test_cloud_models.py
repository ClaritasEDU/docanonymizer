"""Ollama can forward a "cloud" model's prompts. Nothing may be sent to one."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import llm
from docanon.core.errors import EgressDenied, ModelError
from docanon.models import OllamaModel, OpenAIModel

SECRET = "Ava Lee"


@pytest.fixture
def server():
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, json.dumps(body)))
            a = {"response": "[]", "done": True, "done_reason": "stop"}
            if self.path == "/api/show":
                a = {"details": {}} if body["model"] == "local" else {"remote_host": "https://ollama.com:443", "remote_model": "x"}
            b = json.dumps(a).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}", seen
    s.shutdown()


@pytest.mark.parametrize("model", ["gpt-oss:120b-cloud", "qwen3:cloud", "innocent-alias"])
@pytest.mark.parametrize("style", ["ollama", "openai"])
def test_no_text_reaches_a_cloud_model(server, model, style):
    url, seen = server
    with pytest.raises(EgressDenied):
        (OllamaModel if style == "ollama" else OpenAIModel)(url, model).complete(SECRET)
    ep = {"id": "e", "nickname": "e", "base_url": url, "api_style": style, "default_model": model}
    with pytest.raises((EgressDenied, llm.LLMError)):
        llm.llm_call(SECRET, ep)
    assert not [x for x in seen if x[0] != "/api/show" or SECRET in x[1]]


def test_a_local_model_still_works(server):
    url, _ = server
    assert OllamaModel(url, "local").complete("x") == "[]"


@pytest.mark.parametrize("status", [404, 403, 500])
def test_no_clear_answer_means_no_text(status):
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        with pytest.raises(ModelError):
            OllamaModel(f"http://127.0.0.1:{s.server_port}", "alias").complete(SECRET)
        assert not [x for x in seen if SECRET.encode() in x]
    finally:
        s.shutdown()
