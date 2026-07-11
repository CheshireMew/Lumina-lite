from __future__ import annotations

import json
from collections.abc import Iterator
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack


POLLINATIONS_AUTH_BASE_URL = "https://gen.pollinations.ai/v1"
POLLINATIONS_ANONYMOUS_CHAT_URL = "https://text.pollinations.ai/openai"


class PollinationsLLMProvider:
    provider_id = "pollinations"

    def __init__(
        self,
        *,
        model: str,
        base_url: str = POLLINATIONS_AUTH_BASE_URL,
        api_key: str = "",
        anonymous_url: str = POLLINATIONS_ANONYMOUS_CHAT_URL,
        timeout: float = 120.0,
    ) -> None:
        self.model = model
        self.base_url = (base_url or POLLINATIONS_AUTH_BASE_URL).rstrip("/")
        clean_api_key = api_key.strip()
        self.api_key = "" if clean_api_key.lower() in {"none", "null"} else clean_api_key
        self.anonymous_url = anonymous_url
        self.timeout = timeout

    def generate_reply(self, context: CompanionContext, pack: ContextPack) -> str:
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
            with urlopen(request, timeout=self.timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if exc.code == 403 and "1010" in detail:
                detail = (
                    f"{detail}. 当前请求被 Pollinations 的访问规则拦截；"
                    "请确认请求头、网络或代理没有被 Cloudflare 拦截。"
                )
            raise RuntimeError(f"Pollinations request failed: HTTP {exc.code}: {detail}") from exc
        except URLError as exc:
            raise RuntimeError(f"Pollinations request failed: {exc.reason}") from exc

        return str(data["choices"][0]["message"].get("content") or "").strip()

    def stream_reply(self, context: CompanionContext, pack: ContextPack) -> Iterator[str]:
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
            with urlopen(request, timeout=self.timeout) as response:
                for raw_line in response:
                    chunk = _parse_stream_line(raw_line)
                    if chunk is not None:
                        yield chunk
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Pollinations stream failed: HTTP {exc.code}: {detail}") from exc
        except URLError as exc:
            raise RuntimeError(f"Pollinations stream failed: {exc.reason}") from exc

    def _messages(self, context: CompanionContext, pack: ContextPack) -> list[dict[str, str]]:
        system_parts = [
            pack.system_prompt.strip()
            or (
                "你是夜希，一个本地优先、长期陪伴用户的 AI 虚拟伴侣。"
                "你有记忆，也有温度；默认用自然、简洁、直接但温柔的中文回应。"
                "普通聊天时不要把用户当成工单，不要声称已经执行本地操作；"
                "只有用户明确开启 Agent 模式并授权工作区后，才汇报实际执行结果。"
            ),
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
        if not self.api_key:
            return self.anonymous_url
        return f"{self.base_url}/chat/completions"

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
