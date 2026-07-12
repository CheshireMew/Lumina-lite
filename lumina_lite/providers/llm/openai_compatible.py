from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.config.defaults import DEFAULT_SYSTEM_PROMPT, render_system_prompt
from lumina_lite.providers.types import ProviderRequestError

logger = logging.getLogger("lumina_lite.ai")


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
        streaming: bool = True,
        context_window_tokens: int = 16_384,
        max_output_tokens: int = 2_048,
    ) -> None:
        self.provider_id = connection_id
        self.model = model
        self.endpoint = endpoint.strip()
        clean_api_key = api_key.strip()
        self.api_key = "" if clean_api_key.lower() in {"none", "null"} else clean_api_key
        self.timeout = timeout
        self.streaming = streaming
        self.context_window_tokens = max(2_048, int(context_window_tokens))
        self.max_output_tokens = max(256, min(int(max_output_tokens), self.context_window_tokens // 2))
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
        return self._generate_reply(context, pack, prepared)

    def _generate_reply(
        self,
        context: CompanionContext,
        pack: ContextPack,
        prepared: _PreparedRequest,
    ) -> str:
        if self._request_cancelled(prepared):
            return ""
        payload = {
            "model": self.model,
            "messages": self._messages(context, pack),
            "stream": False,
            "max_tokens": self.max_output_tokens,
        }
        started_at = time.perf_counter()
        self._log_request(prepared, payload, context=context, pack=pack)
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
            self._log_error(prepared, context=context, pack=pack, kind="http_error", detail=detail, duration_seconds=time.perf_counter() - started_at, status_code=exc.code)
            raise _http_error(exc.code, detail) from exc
        except URLError as exc:
            if self._request_cancelled(prepared):
                return ""
            self._log_error(prepared, context=context, pack=pack, kind="url_error", detail=str(exc.reason), duration_seconds=time.perf_counter() - started_at)
            raise _url_error(exc.reason) from exc
        except TimeoutError as exc:
            if self._request_cancelled(prepared):
                return ""
            self._log_error(prepared, context=context, pack=pack, kind="timeout", detail=str(exc), duration_seconds=time.perf_counter() - started_at)
            raise ProviderRequestError("timeout", detail=str(exc)) from exc
        except OSError as exc:
            if self._request_cancelled(prepared):
                return ""
            self._log_error(prepared, context=context, pack=pack, kind="network", detail=str(exc), duration_seconds=time.perf_counter() - started_at)
            raise ProviderRequestError("network", detail=str(exc)) from exc
        except (KeyError, TypeError, ValueError) as exc:
            if self._request_cancelled(prepared):
                return ""
            self._log_error(prepared, context=context, pack=pack, kind="invalid_response", detail=str(exc), duration_seconds=time.perf_counter() - started_at)
            raise ProviderRequestError("invalid_response", detail=str(exc)) from exc
        finally:
            self._release_response(prepared)

        try:
            content = str(data["choices"][0]["message"].get("content") or "").strip()
        except (KeyError, TypeError, IndexError) as exc:
            raise ProviderRequestError("invalid_response", detail=str(exc)) from exc
        self._log_response(
            prepared,
            context=context,
            pack=pack,
            content=content,
            duration_seconds=time.perf_counter() - started_at,
            outcome="completed",
            response=data,
        )
        return content

    def stream_reply(self, context: CompanionContext, pack: ContextPack) -> Iterator[str]:
        prepared = self._consume_prepared_request()
        if not self.streaming:
            return self._single_reply(context, pack, prepared)
        return self._stream_reply(context, pack, prepared)

    def _single_reply(
        self,
        context: CompanionContext,
        pack: ContextPack,
        prepared: _PreparedRequest,
    ) -> Iterator[str]:
        reply = self._generate_reply(context, pack, prepared)
        if reply:
            yield reply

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
            "max_tokens": self.max_output_tokens,
        }
        started_at = time.perf_counter()
        chunks: list[str] = []
        outcome = "failed"
        self._log_request(prepared, payload, context=context, pack=pack)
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
                        outcome = "cancelled"
                        return
                    chunk = _parse_stream_line(raw_line)
                    if chunk is not None:
                        chunks.append(chunk)
                        yield chunk
                outcome = "completed"
        except HTTPError as exc:
            if self._request_cancelled(prepared):
                return
            detail = exc.read().decode("utf-8", errors="replace")
            self._log_error(prepared, context=context, pack=pack, kind="http_error", detail=detail, duration_seconds=time.perf_counter() - started_at, status_code=exc.code)
            raise _http_error(exc.code, detail) from exc
        except URLError as exc:
            if self._request_cancelled(prepared):
                return
            self._log_error(prepared, context=context, pack=pack, kind="url_error", detail=str(exc.reason), duration_seconds=time.perf_counter() - started_at)
            raise _url_error(exc.reason) from exc
        except TimeoutError as exc:
            if self._request_cancelled(prepared):
                return
            self._log_error(prepared, context=context, pack=pack, kind="timeout", detail=str(exc), duration_seconds=time.perf_counter() - started_at)
            raise ProviderRequestError("timeout", detail=str(exc)) from exc
        except OSError as exc:
            if self._request_cancelled(prepared):
                return
            self._log_error(prepared, context=context, pack=pack, kind="network", detail=str(exc), duration_seconds=time.perf_counter() - started_at)
            raise ProviderRequestError("network", detail=str(exc)) from exc
        except (TypeError, ValueError) as exc:
            if self._request_cancelled(prepared):
                return
            self._log_error(prepared, context=context, pack=pack, kind="invalid_response", detail=str(exc), duration_seconds=time.perf_counter() - started_at)
            raise ProviderRequestError("invalid_response", detail=str(exc)) from exc
        finally:
            self._release_response(prepared)
            self._log_response(
                prepared,
                context=context,
                pack=pack,
                content="".join(chunks),
                duration_seconds=time.perf_counter() - started_at,
                outcome=outcome,
            )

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
            or render_system_prompt(DEFAULT_SYSTEM_PROMPT, name=context.character_id),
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
        if pack.continuity_context.strip():
            system_parts.append("对话接续：\n" + pack.continuity_context.strip())
        if pack.companion_state.strip():
            system_parts.append("当前伴侣判断：\n" + pack.companion_state.strip())
        if pack.capability_boundary.strip():
            system_parts.append("能力边界：\n" + pack.capability_boundary.strip())

        messages = [{"role": "system", "content": "\n\n".join(system_parts)}]
        messages.extend(
            {"role": message.role, "content": message.content}
            for message in pack.conversation_messages
            if message.role in {"user", "assistant"} and message.content.strip()
        )
        messages.append({"role": "user", "content": pack.user_message})
        return messages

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

    def _log_request(
        self,
        prepared: _PreparedRequest,
        payload: dict[str, object],
        *,
        context: CompanionContext,
        pack: ContextPack,
    ) -> None:
        logger.info(
            "AI REQUEST | purpose=%s | session_id=%s | turn_id=%s | request_id=%s | provider=%s | model=%s "
            "| endpoint=%s | stream=%s | timeout=%.1fs | max_output_tokens=%s\n"
            "----- LLM REQUEST MESSAGES BEGIN -----\n%s\n----- LLM REQUEST MESSAGES END -----",
            pack.request_purpose,
            context.session_id,
            context.turn_id,
            prepared.request_id,
            self.provider_id,
            self.model,
            self.endpoint.split("?", 1)[0],
            bool(payload.get("stream")),
            self.timeout,
            payload.get("max_tokens"),
            json.dumps(payload.get("messages", []), ensure_ascii=False, indent=2),
        )

    def _log_response(
        self,
        prepared: _PreparedRequest,
        *,
        context: CompanionContext,
        pack: ContextPack,
        content: str,
        duration_seconds: float,
        outcome: str,
        response: object | None = None,
    ) -> None:
        logger.info(
            "AI RESPONSE | purpose=%s | session_id=%s | turn_id=%s | request_id=%s | provider=%s | model=%s "
            "| outcome=%s | duration=%.3fs | chars=%s\n"
            "----- LLM RESPONSE CONTENT BEGIN -----\n%s\n----- LLM RESPONSE CONTENT END -----%s",
            pack.request_purpose,
            context.session_id,
            context.turn_id,
            prepared.request_id,
            self.provider_id,
            self.model,
            outcome,
            duration_seconds,
            len(content),
            content,
            (
                "\n----- LLM RESPONSE RAW BEGIN -----\n"
                + json.dumps(response, ensure_ascii=False, indent=2, default=str)
                + "\n----- LLM RESPONSE RAW END -----"
                if response is not None
                else ""
            ),
        )

    def _log_error(
        self,
        prepared: _PreparedRequest,
        *,
        context: CompanionContext,
        pack: ContextPack,
        kind: str,
        detail: str,
        duration_seconds: float,
        status_code: int = 0,
    ) -> None:
        logger.error(
            "AI RESPONSE ERROR | purpose=%s | session_id=%s | turn_id=%s | request_id=%s "
            "| provider=%s | model=%s | kind=%s | status_code=%s | duration=%.3fs\n"
            "----- LLM ERROR RESPONSE BEGIN -----\n%s\n----- LLM ERROR RESPONSE END -----",
            pack.request_purpose,
            context.session_id,
            context.turn_id,
            prepared.request_id,
            self.provider_id,
            self.model,
            kind,
            status_code,
            duration_seconds,
            detail,
        )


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


def _http_error(status_code: int, detail: str) -> ProviderRequestError:
    if status_code in {401, 403}:
        kind = "authentication"
    elif status_code == 429:
        kind = "rate_limit"
    elif status_code >= 500:
        kind = "unavailable"
    else:
        kind = "request"
    return ProviderRequestError(kind, detail=detail, status_code=status_code)


def _url_error(reason: object) -> ProviderRequestError:
    detail = str(reason)
    kind = "timeout" if isinstance(reason, TimeoutError) or "timed out" in detail.lower() else "network"
    return ProviderRequestError(kind, detail=detail)
