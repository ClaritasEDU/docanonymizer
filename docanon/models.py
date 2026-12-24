"""Local model clients. They reach one enrolled local server and nothing else
(see security/netguard.py). Prompts and answers are never logged.

Anything with a `name` and `complete(prompt, schema) -> str` works as a model,
so a host application can pass its own.
"""

from __future__ import annotations

import json
from typing import Iterator, Optional

import requests

from .core.errors import EgressDenied, ModelError
from .security.netguard import LocalHTTP, refuse_forwarding


class _Client:
    def __init__(self, url: str, model: str, *, ca_file: Optional[str] = None, client_cert=None, api_key: str = "",
                 trusted_internal=frozenset(), context_tokens: int = 8192, stall_timeout_s: int = 180):
        self.name, self._stall, self._ctx = model, stall_timeout_s, context_tokens
        self._key = api_key
        self._http = LocalHTTP(url, ca_file=ca_file, client_cert=client_cert, trusted_internal=frozenset(trusted_internal))

    def _lines(self, path: str, body: dict) -> Iterator[str]:
        h = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        try:
            refuse_forwarding(self._http, self.name, h, ollama=isinstance(self, OllamaModel))
            r = self._http.request("POST", path, json=body, headers=h, stream=True, timeout=(10, self._stall))
            if r.status_code != 200:
                # A model server can echo the prompt in its error. Say only the status.
                raise ModelError(f"the local model server answered with status {r.status_code}", code="model_unavailable")
            for raw in r.iter_lines():
                if raw:
                    yield raw.decode("utf-8", "replace")
        except EgressDenied:
            raise
        except requests.RequestException:
            raise ModelError("the local model server cannot be reached", code="model_unavailable") from None

    def ready(self) -> bool:
        try:
            return self._http.request("GET", self._ping, timeout=5).status_code == 200
        except (EgressDenied, requests.RequestException):
            return False


class OllamaModel(_Client):
    _ping = "/api/tags"

    def complete(self, prompt: str, schema: Optional[dict] = None) -> str:
        body = {"model": self.name, "prompt": prompt, "stream": True,
                "options": {"temperature": 0, "num_ctx": self._ctx, "num_predict": _room(prompt, self._ctx, schema)}}
        if schema:
            body["format"] = schema
        out, done = [], None
        for line in self._lines("/api/generate", body):
            try:
                o = json.loads(line)
            except ValueError:
                raise ModelError("the local model server sent an unreadable answer") from None
            if o.get("error"):
                raise ModelError("the local model server reported an error")
            out.append(o.get("response") or "")
            if o.get("done"):
                done = o.get("done_reason") or "stop"
        return _finished("".join(out), done)


class OpenAIModel(_Client):
    """For vLLM, llama.cpp, LM Studio and other local servers of that style."""
    _ping = "/v1/models"

    def complete(self, prompt: str, schema: Optional[dict] = None) -> str:
        body = {"model": self.name, "stream": True, "temperature": 0, "max_tokens": _room(prompt, self._ctx, schema),
                "messages": [{"role": "user", "content": prompt}]}
        if schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
        out, done = [], None
        for line in self._lines("/v1/chat/completions", body):
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                done = done or "stop"
                break
            try:
                ch = (json.loads(data).get("choices") or [{}])[0]
            except (ValueError, AttributeError):
                raise ModelError("the local model server sent an unreadable answer") from None
            out.append((ch.get("delta") or {}).get("content") or "")
            done = ch.get("finish_reason") or done
        return _finished("".join(out), done)


def _room(prompt: str, ctx: int, schema) -> int:
    """Longest answer to wait for. Small models can repeat themselves without
    end; a list of what is in a text is never much longer than the text."""
    room = len(prompt) // 2 + 256 if schema else 4096
    return max(256, min(room, 4096, ctx - len(prompt) // 4))


def _finished(text: str, reason: Optional[str]) -> str:
    """A cut-off answer must never pass as a complete one."""
    if reason is None:
        raise ModelError("the local model stopped before it finished")
    if reason == "length":
        raise ModelError("the local model ran out of room for its answer", code="model_truncated")
    return text
