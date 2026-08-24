from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from lumina_lite.config.defaults import (
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    DEFAULT_MAX_OUTPUT_TOKENS,
)
from lumina_lite.config.value_boundaries import (
    MIN_CONTEXT_WINDOW_TOKENS,
    MIN_OUTPUT_TOKENS,
)
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.context_pack import ContextPack
from lumina_lite.contracts.providers import ProviderRequestError
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads

if TYPE_CHECKING:
    from lumina_lite.config.ai_connections import ResolvedChatConnection

logger = logging.getLogger("lumina_lite.ai")

MAX_JSON_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_STREAM_LINE_BYTES = 1024 * 1024
MAX_STREAM_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_ERROR_RESPONSE_BYTES = 64 * 1024


@dataclass(frozen=True)
class _PreparedRequest:
    request_id: int
    cancel_generation: int


@dataclass(frozen=True)
class _ResponseSession:
    response: Any | None
    started_at: float


class _RequestCancelled(Exception):
    pass


class OpenAICompatibleLLMProvider:

    @classmethod
    def from_connection(
        cls,
        connection: ResolvedChatConnection,
        *,
        timeout: float = 30.0,
    ) -> OpenAICompatibleLLMProvider:
        if not connection.available:
            raise ValueError(
                connection.reason or "Cannot create a provider from an unavailable connection."
            )
        return cls(
            connection_id=connection.profile_id,
            endpoint=connection.endpoint,
            model=connection.model,
            api_key=connection.api_key,
            timeout=timeout,
            streaming=connection.streaming,
            context_window_tokens=connection.context_window_tokens,
            max_output_tokens=connection.max_output_tokens,
        )

    def __init__(
        self,
        *,
        connection_id: str,
        endpoint: str,
        model: str,
        api_key: str = "",
        timeout: float = 30.0,
        streaming: bool = True,
        context_window_tokens: int = DEFAULT_CONTEXT_WINDOW_TOKENS,
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    ) -> None:
        self.provider_id = connection_id
        self.model = model
        self.endpoint = endpoint.strip()
        clean_api_key = api_key.strip()
        self.api_key = "" if clean_api_key.lower() in {"none", "null"} else clean_api_key
        self.timeout = timeout
        self.streaming = streaming
        self.context_window_tokens = max(
            MIN_CONTEXT_WINDOW_TOKENS,
            int(context_window_tokens),
        )
        self.max_output_tokens = max(
            MIN_OUTPUT_TOKENS,
            min(int(max_output_tokens), self.context_window_tokens // 2),
        )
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
        payload = self._payload(context, pack, stream=False)
        try:
            with self._response_session(
                prepared,
                payload,
                context=context,
                pack=pack,
            ) as session:
                if session.response is None:
                    return ""
                raw_response = _read_bounded_response(
                    session.response,
                    limit=MAX_JSON_RESPONSE_BYTES,
                    source="model response",
                )
                data = strict_json_loads(raw_response.decode("utf-8"))
                if self._request_cancelled(prepared):
                    return ""
                content = _response_content(data)
        except _RequestCancelled:
            return ""
        self._log_response(
            prepared,
            context=context,
            pack=pack,
            content=content,
            duration_seconds=time.perf_counter() - session.started_at,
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
        payload = self._payload(context, pack, stream=True)
        chunks: list[str] = []
        outcome = "failed"
        started_at = time.perf_counter()
        try:
            with self._response_session(
                prepared,
                payload,
                context=context,
                pack=pack,
            ) as session:
                started_at = session.started_at
                if session.response is None:
                    outcome = "cancelled"
                    return
                for raw_line in _iter_bounded_stream_lines(session.response):
                    if self._request_cancelled(prepared):
                        outcome = "cancelled"
                        return
                    chunk = _parse_stream_line(raw_line)
                    if chunk is not None:
                        chunks.append(chunk)
                        yield chunk
                if not chunks:
                    raise ProviderRequestError(
                        "invalid_response",
                        detail="The model stream completed without any text content.",
                    )
                outcome = "completed"
        except _RequestCancelled:
            outcome = "cancelled"
            return
        finally:
            self._log_response(
                prepared,
                context=context,
                pack=pack,
                content="".join(chunks),
                duration_seconds=time.perf_counter() - started_at,
                outcome=outcome,
            )

    def _payload(
        self,
        context: CompanionContext,
        pack: ContextPack,
        *,
        stream: bool,
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "model": self.model,
            "messages": self._messages(context, pack),
            "stream": stream,
            "max_tokens": self.max_output_tokens,
        }
        if not stream and pack.request_purpose in {
            "conversation_turn",
            "runtime_event_turn",
        }:
            payload["response_format"] = {"type": "json_object"}
        return payload

    @contextmanager
    def _response_session(
        self,
        prepared: _PreparedRequest,
        payload: dict[str, object],
        *,
        context: CompanionContext,
        pack: ContextPack,
    ) -> Iterator[_ResponseSession]:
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
                yield _ResponseSession(None, started_at)
                return
            with response:
                yield _ResponseSession(response, started_at)
        except _RequestCancelled:
            raise
        except ProviderRequestError as exc:
            if self._request_cancelled(prepared):
                raise _RequestCancelled from exc
            self._log_error(
                prepared,
                context=context,
                pack=pack,
                kind=exc.kind,
                detail=exc.detail,
                duration_seconds=time.perf_counter() - started_at,
                status_code=exc.status_code,
            )
            raise
        except (
            HTTPError,
            URLError,
            TimeoutError,
            OSError,
            KeyError,
            TypeError,
            ValueError,
            IndexError,
        ) as exc:
            if self._request_cancelled(prepared):
                raise _RequestCancelled from exc
            self._raise_request_error(
                exc,
                prepared,
                context=context,
                pack=pack,
                started_at=started_at,
            )
        finally:
            self._release_response(prepared)

    def _raise_request_error(
        self,
        exc: Exception,
        prepared: _PreparedRequest,
        *,
        context: CompanionContext,
        pack: ContextPack,
        started_at: float,
    ) -> None:
        status_code = 0
        if isinstance(exc, HTTPError):
            kind = "http_error"
            status_code = exc.code
            detail = _read_bounded_error(exc)
            error = _http_error(exc.code, detail)
        elif isinstance(exc, URLError):
            kind = "url_error"
            detail = str(exc.reason)
            error = _url_error(exc.reason)
        elif isinstance(exc, TimeoutError):
            kind = "timeout"
            detail = str(exc)
            error = ProviderRequestError("timeout", detail=detail)
        elif isinstance(exc, OSError):
            kind = "network"
            detail = str(exc)
            error = ProviderRequestError("network", detail=detail)
        else:
            kind = "invalid_response"
            detail = str(exc)
            error = ProviderRequestError("invalid_response", detail=detail)
        self._log_error(
            prepared,
            context=context,
            pack=pack,
            kind=kind,
            detail=detail,
            duration_seconds=time.perf_counter() - started_at,
            status_code=status_code,
        )
        raise error from exc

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
        if pack.request_purpose in {"conversation_turn", "runtime_event_turn"}:
            system_parts = [pack.system_prompt.strip()]
            if pack.companion_state.strip():
                system_parts.append(pack.companion_state.strip())
            if pack.request_role == "system" and pack.user_message.strip():
                system_parts.append(pack.user_message.strip())
            conversation_messages = [
                {"role": "system", "content": "\n\n".join(system_parts)}
            ]
            conversation_messages.extend(
                {"role": message.role, "content": message.content}
                for message in pack.conversation_messages
                if message.role in {"user", "assistant"} and message.content.strip()
            )
            if pack.request_role != "system":
                conversation_messages.append(
                    {"role": "user", "content": pack.user_message}
                )
            return conversation_messages
        messages: list[dict[str, str]] = []
        if pack.system_prompt.strip():
            messages.append({"role": "system", "content": pack.system_prompt.strip()})
        messages.extend(
            {"role": message.role, "content": message.content}
            for message in pack.conversation_messages
            if message.role in {"user", "assistant"} and message.content.strip()
        )
        messages.append(
            {
                "role": "system" if pack.request_role == "system" else "user",
                "content": pack.user_message,
            }
        )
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
            "| endpoint=%s | stream=%s | timeout=%.1fs | max_output_tokens=%s",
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
        )
        logger.debug(
            "LLM REQUEST MESSAGES | request_id=%s\n"
            "----- LLM REQUEST MESSAGES BEGIN -----\n%s\n----- LLM REQUEST MESSAGES END -----",
            prepared.request_id,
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
            "| outcome=%s | duration=%.3fs | chars=%s",
            pack.request_purpose,
            context.session_id,
            context.turn_id,
            prepared.request_id,
            self.provider_id,
            self.model,
            outcome,
            duration_seconds,
            len(content),
        )
        logger.debug(
            "LLM RESPONSE DETAIL | request_id=%s\n"
            "----- LLM RESPONSE CONTENT BEGIN -----\n%s\n----- LLM RESPONSE CONTENT END -----%s",
            prepared.request_id,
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
    try:
        line = raw_line.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise ProviderRequestError(
            "invalid_response",
            detail="The model stream returned invalid UTF-8.",
        ) from exc
    if not line:
        return None
    if line.startswith(":") or line.startswith(("event:", "id:", "retry:")):
        return None
    if line.startswith("data:"):
        line = line[5:].strip()
    if not line or line == "[DONE]":
        return None
    try:
        data = strict_json_loads(line)
    except JsonDocumentError as exc:
        raise ProviderRequestError(
            "invalid_response",
            detail=f"The model stream returned malformed JSON: {_detail_preview(line)}",
        ) from exc

    if not isinstance(data, dict):
        raise ProviderRequestError(
            "invalid_response",
            detail="The model stream returned a non-object JSON payload.",
        )
    _raise_payload_error(data)

    choices = data.get("choices")
    if choices == [] and "usage" in data:
        return None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProviderRequestError(
            "invalid_response",
            detail="The model stream did not contain a valid choices list.",
        )
    choice = choices[0]
    delta = choice.get("delta")
    message = choice.get("message")
    container = delta if isinstance(delta, dict) else message
    if not isinstance(container, dict):
        if choice.get("finish_reason") is not None:
            return None
        raise ProviderRequestError(
            "invalid_response",
            detail="The model stream choice did not contain a message delta.",
        )
    if "content" not in container or container.get("content") is None:
        return None
    return _content_text(container.get("content"), source="model stream")


def _read_bounded_response(response: Any, *, limit: int, source: str) -> bytes:
    content = response.read(limit + 1)
    if not isinstance(content, bytes):
        raise ProviderRequestError(
            "invalid_response",
            detail=f"The {source} did not return bytes.",
        )
    if len(content) > limit:
        raise ProviderRequestError(
            "invalid_response",
            detail=f"The {source} exceeded the {limit}-byte limit.",
        )
    return content


def _iter_bounded_stream_lines(response: Any) -> Iterator[bytes]:
    total = 0
    readline = getattr(response, "readline", None)
    if callable(readline):
        while True:
            raw_line = readline(MAX_STREAM_LINE_BYTES + 1)
            if not raw_line:
                return
            total = _validate_stream_line(raw_line, total=total)
            yield raw_line
    else:
        for raw_line in response:
            total = _validate_stream_line(raw_line, total=total)
            yield raw_line


def _validate_stream_line(raw_line: object, *, total: int) -> int:
    if not isinstance(raw_line, bytes):
        raise ProviderRequestError(
            "invalid_response",
            detail="The model stream returned a non-byte line.",
        )
    if len(raw_line) > MAX_STREAM_LINE_BYTES:
        raise ProviderRequestError(
            "invalid_response",
            detail=f"The model stream line exceeded the {MAX_STREAM_LINE_BYTES}-byte limit.",
        )
    next_total = total + len(raw_line)
    if next_total > MAX_STREAM_RESPONSE_BYTES:
        raise ProviderRequestError(
            "invalid_response",
            detail=f"The model stream exceeded the {MAX_STREAM_RESPONSE_BYTES}-byte limit.",
        )
    return next_total


def _read_bounded_error(error: HTTPError) -> str:
    content = error.read(MAX_ERROR_RESPONSE_BYTES + 1)
    truncated = len(content) > MAX_ERROR_RESPONSE_BYTES
    text = content[:MAX_ERROR_RESPONSE_BYTES].decode("utf-8", errors="replace")
    if truncated:
        text = text.rstrip() + "\n...[error response truncated]"
    return text


def _response_content(data: object) -> str:
    if not isinstance(data, dict):
        raise ProviderRequestError(
            "invalid_response",
            detail="The model returned a non-object JSON payload.",
        )
    _raise_payload_error(data)
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProviderRequestError(
            "invalid_response",
            detail="The model response did not contain a valid choices list.",
        )
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise ProviderRequestError(
            "invalid_response",
            detail="The model response did not contain a valid message.",
        )
    content = _content_text(message.get("content"), source="model response").strip()
    if not content:
        raise ProviderRequestError(
            "invalid_response",
            detail="The model response contained no text.",
        )
    return content


def _content_text(content: object, *, source: str) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                raise ProviderRequestError(
                    "invalid_response",
                    detail=f"The {source} contained an invalid content part.",
                )
            text = item.get("text")
            if isinstance(text, str):
                parts.append(text)
        if parts:
            return "".join(parts)
    raise ProviderRequestError(
        "invalid_response",
        detail=f"The {source} did not contain text content.",
    )


def _raise_payload_error(data: dict[str, object]) -> None:
    error = data.get("error")
    if error is None:
        return
    if isinstance(error, dict):
        message = str(error.get("message") or "").strip()
        code = str(error.get("code") or error.get("type") or "").strip()
    else:
        message = str(error).strip()
        code = ""
    detail = message or code or "The model service returned an error payload."
    classifier = f"{code} {message}".casefold()
    if any(marker in classifier for marker in ("auth", "unauthorized", "forbidden", "api key")):
        kind = "authentication"
    elif any(marker in classifier for marker in ("rate", "quota", "billing", "credit")):
        kind = "rate_limit"
    elif any(marker in classifier for marker in ("unavailable", "overload", "capacity")):
        kind = "unavailable"
    else:
        kind = "request"
    raise ProviderRequestError(kind, detail=_detail_preview(detail))


def _detail_preview(value: str, limit: int = 500) -> str:
    clean = value.replace("\r", " ").replace("\n", " ").strip()
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _http_error(status_code: int, detail: str) -> ProviderRequestError:
    if status_code in {401, 403}:
        kind = "authentication"
    elif status_code in {402, 429}:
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
