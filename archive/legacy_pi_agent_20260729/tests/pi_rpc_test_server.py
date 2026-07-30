from __future__ import annotations

"""Archived test server for the removed Pi Agent backend."""

import json
import threading
from contextlib import AbstractContextManager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def pi_tool_call(name: str, arguments: dict[str, object]) -> dict[str, object]:
    return {
        "kind": "tool",
        "name": name,
        "arguments": arguments,
    }


def pi_text_response(text: str) -> dict[str, object]:
    return {"kind": "text", "text": text}


class PiOpenAiTestServer(AbstractContextManager["PiOpenAiTestServer"]):
    def __init__(self, responses: list[dict[str, object]]) -> None:
        self._responses = list(responses)
        self.requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("Pi test server has not started.")
        host, port = self._server.server_address
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> "PiOpenAiTestServer":
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length") or "0")
                payload = json.loads(self.rfile.read(length))
                owner.requests.append(
                    {
                        "path": self.path,
                        "authorization": self.headers.get("authorization"),
                        "payload": payload,
                    }
                )
                if not owner._responses:
                    self.send_error(500, "No queued Pi test response.")
                    return
                response = owner._responses.pop(0)
                body = _openai_sse_body(response)
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(body)))
                self.send_header("connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="lumina-pi-openai-test-server",
            daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)


def _openai_sse_body(response: dict[str, object]) -> bytes:
    kind = str(response.get("kind") or "")
    if kind == "tool":
        name = str(response.get("name") or "")
        arguments = response.get("arguments")
        delta: dict[str, object] = {
            "role": "assistant",
            "tool_calls": [
                {
                    "index": 0,
                    "id": f"call_{name}",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps(arguments, ensure_ascii=False),
                    },
                }
            ],
        }
        finish_reason = "tool_calls"
    elif kind == "text":
        delta = {
            "role": "assistant",
            "content": str(response.get("text") or ""),
        }
        finish_reason = "stop"
    else:
        raise ValueError(f"Unsupported Pi test response kind: {kind}")

    chunks = [
        {
            "id": "chatcmpl-lumina-test",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "lumina-test-model",
            "choices": [
                {
                    "index": 0,
                    "delta": delta,
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "chatcmpl-lumina-test",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "lumina-test-model",
            "choices": [
                {
                    "index": 0,
                    "delta": {},
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
                "prompt_tokens_details": {"cached_tokens": 0},
                "completion_tokens_details": {"reasoning_tokens": 0},
            },
        },
    ]
    lines = [
        *(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks),
        "data: [DONE]\n\n",
    ]
    return "".join(lines).encode("utf-8")
