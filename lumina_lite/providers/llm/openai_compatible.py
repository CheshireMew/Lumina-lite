from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.config.defaults import DEFAULT_SYSTEM_PROMPT


@dataclass(frozen=True)
class _PreparedRequest:
    request_id: int
    cancel_generation: int


class OpenAICompatibleLLMProvider:

    def __init__(
        self,
        *,
        connection_id: str,
        endpoint: str,
        model: str,
        api_key: str = "",
        timeout: float = 30.0,
    ) -> None:
        self.provider_id = connection_id
        self.model = model
        self.endpoint = endpoint.strip()
        clean_api_key = api_key.strip()
        self.api_key = "" if clean_api_key.lower() in {"none", "null"} else clean_api_key
        self.timeout = timeout
        self._request_lock = threading.Lock()
        self._cancel_generation = 0
        self._next_request_id = 0
        self._request_local = threading.local()
        self._active_responses: dict[int, Any] = {}

    def start(self) -> None:
        with self._request_lock:
            self._next_request_id += 1
            prepared = _PreparedRequest(
                request_id=self._next_request_id,
                cancel_generation=self._cancel_generation,
            )
        self._request_local.prepared = prepared

    def generate_reply(self, context: CompanionContext, pack: ContextPack) -> str:
        prepared = self._consume_prepared_request()
        if self._request_cancelled(prepared):
            return ""
        payload = {
            "model": self.model,
            "messages": self._messages(context, pack),
            "stream": False,
        }
        request = Request(
            self._chat_url(),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        try:
            response = urlopen(request, timeout=self.timeout)
            if not self._track_response(response, prepared):
                response.close()
                return ""
            with response:
                data = json.loads(response.read().decode("utf-8"))
                if self._request_cancelled(prepared):
                    return ""
        except HTTPError as exc:
            if self._request_cancelled(prepared):
                return ""
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"AI connection request failed: HTTP {exc.code}: {detail}") from exc
        except URLError as exc:
            if self._request_cancelled(prepared):
                return ""
            raise RuntimeError(f"AI connection request failed: {exc.reason}") from exc
        except (OSError, ValueError):
            if self._request_cancelled(prepared):
                return ""
            raise
        finally:
            self._release_response(prepared)

        return str(data["choices"][0]["message"].get("content") or "").strip()

    def stream_reply(self, context: CompanionContext, pack: ContextPack) -> Iterator[str]:
        prepared = self._consume_prepared_request()
        return self._stream_reply(context, pack, prepared)

    def _stream_reply(
        self,
        context: CompanionContext,
        pack: ContextPack,
        prepared: _PreparedRequest,
    ) -> Iterator[str]:
        if self._request_cancelled(prepared):
            return
        payload = {
            "model": self.model,
            "messages": self._messages(context, pack),
            "stream": True,
        }
        request = Request(
            self._chat_url(),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        try:
            response = urlopen(request, timeout=self.timeout)
            if not self._track_response(response, prepared):
                response.close()
                return
            with response:
                for raw_line in response:
                    if self._request_cancelled(prepared):
                        return
                    chunk = _parse_stream_line(raw_line)
                    if chunk is not None:
                        yield chunk
        except HTTPError as exc:
            if self._request_cancelled(prepared):
                return
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"AI connection stream failed: HTTP {exc.code}: {detail}") from exc
        except URLError as exc:
            if self._request_cancelled(prepared):
                return
            raise RuntimeError(f"AI connection stream failed: {exc.reason}") from exc
        except (OSError, ValueError):
            if self._request_cancelled(prepared):
                return
            raise
        finally:
            self._release_response(prepared)

    def stop(self) -> None:
        with self._request_lock:
            self._cancel_generation += 1
            responses = tuple(self._active_responses.values())
            self._active_responses.clear()
        for response in responses:
            response.close()

    def _consume_prepared_request(self) -> _PreparedRequest:
        prepared = getattr(self._request_local, "prepared", None)
        if not isinstance(prepared, _PreparedRequest):
            raise RuntimeError("LLM request must be started before generating a reply.")
        del self._request_local.prepared
        return prepared

    def _request_cancelled(self, prepared: _PreparedRequest) -> bool:
        with self._request_lock:
            return prepared.cancel_generation != self._cancel_generation

    def _track_response(self, response: Any, prepared: _PreparedRequest) -> bool:
        with self._request_lock:
            if prepared.cancel_generation != self._cancel_generation:
                return False
            self._active_responses[prepared.request_id] = response
            return True

    def _release_response(self, prepared: _PreparedRequest) -> None:
        with self._request_lock:
            self._active_responses.pop(prepared.request_id, None)

    def _messages(self, context: CompanionContext, pack: ContextPack) -> list[dict[str, str]]:
        system_parts = [
            pack.system_prompt.strip()
            or DEFAULT_SYSTEM_PROMPT,
            f"当前用户名：{context.user_name}",
        ]
        memory_sections = [
            ("用户画像", pack.profile_context),
            ("关系状态", pack.relationship_context),
            ("用户偏好", pack.preferences_context),
            ("长期指令", pack.instructions_context),
            ("相关事件", pack.episodes_context),
        ]
        structured_memory = "\n\n".join(
            f"## {title}\n{text.strip()}"
            for title, text in memory_sections
            if text.strip()
        )
        if structured_memory:
            system_parts.append("长期记忆：\n" + structured_memory)
        elif pack.memory_context.strip():
            system_parts.append("长期记忆：\n" + pack.memory_context.strip())
        if pack.recent_turns.strip():
            system_parts.append("最近对话：\n" + pack.recent_turns.strip())
        if pack.companion_state.strip():
            system_parts.append("当前伴侣判断：\n" + pack.companion_state.strip())
        if pack.capability_boundary.strip():
            system_parts.append("能力边界：\n" + pack.capability_boundary.strip())

        return [
            {"role": "system", "content": "\n\n".join(system_parts)},
            {"role": "user", "content": pack.user_message},
        ]

    def _chat_url(self) -> str:
        return self.endpoint

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 LuminaLite/0.1",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers


def _parse_stream_line(raw_line: bytes) -> str | None:
    line = raw_line.decode("utf-8", errors="replace").strip()
    if not line:
        return None
    if line.startswith("data:"):
        line = line[5:].strip()
    if line == "[DONE]":
        return None
    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        return None

    choices = data.get("choices")
    if not choices:
        return None
    delta = choices[0].get("delta") or {}
    content = delta.get("content")
    if isinstance(content, str):
        return content
    message = choices[0].get("message") or {}
    content = message.get("content")
    return content if isinstance(content, str) else None
