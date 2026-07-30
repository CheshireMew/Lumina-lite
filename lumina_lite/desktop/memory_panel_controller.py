from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol
from uuid import uuid4

from lumina_lite.desktop.i18n import Translator
from lumina_lite.desktop.memory_presentation import (
    format_memory_item_detail,
    memory_item_preview,
    readable_memory_text,
)

MEMORY_PAGE_SIZE = 50


class MemoryPanelRuntime(Protocol):
    def memory_snapshot(self) -> dict[str, str]:
        ...

    def conversation_curation_recovery(self) -> dict[str, object]:
        ...

    def reset_conversation_curation_state(self) -> str:
        ...

    def memory_items_page(
        self,
        *,
        status: str = "",
        category: str = "",
        page: int = 1,
        page_size: int = MEMORY_PAGE_SIZE,
    ) -> dict[str, object]:
        ...

    def create_memory_item(
        self,
        *,
        category: str,
        content: str,
        scope_kind: str = "global",
    ) -> str:
        ...

    def confirm_memory_item(self, memory_id: str) -> bool:
        ...

    def archive_memory_item(self, memory_id: str) -> bool:
        ...

    def update_memory_item_content(
        self,
        memory_id: str,
        content: str,
        *,
        scope_kind: str | None = None,
    ) -> bool:
        ...

    def confirm_pending_memory_items(self) -> list[dict[str, object]]:
        ...

    def archive_pending_memory_items(self) -> list[dict[str, object]]:
        ...

    def rebuild_memory_index(self) -> int:
        ...


class MemoryPanelController:
    """Owns the asynchronous memory-panel state and actions."""

    def __init__(
        self,
        *,
        runtime: MemoryPanelRuntime,
        translator: Callable[[], Translator],
        start_task: Callable[[str, Any, Any], None],
        show_toast: Callable[[str, str, str], None],
        emit_changed: Callable[[], None],
        create_finished: Callable[[str, bool, str], None] | None = None,
    ) -> None:
        self._runtime = runtime
        self._translator = translator
        self._start_task = start_task
        self._show_toast = show_toast
        self._emit_changed = emit_changed
        self._create_finished = create_finished
        self._items: list[dict[str, object]] = []
        self._snapshot: dict[str, str] = {}
        self._curation_recovery: dict[str, object] = {
            "required": False,
            "count": 0,
            "reason_codes": [],
        }
        self._status_filter = ""
        self._category_filter = ""
        self._page = 1
        self._page_size = MEMORY_PAGE_SIZE
        self._total = 0
        self._has_previous = False
        self._has_next = False
        self._refresh_generation = 0
        self._curation_reset_running = False
        self._shutdown_requested = False

    @property
    def items(self) -> list[dict[str, object]]:
        return list(self._items)

    @property
    def snapshot(self) -> dict[str, str]:
        return dict(self._snapshot)

    @property
    def curation_recovery(self) -> dict[str, object]:
        result = dict(self._curation_recovery)
        reason_codes = result.get("reason_codes")
        result["reason_codes"] = (
            list(reason_codes) if isinstance(reason_codes, list) else []
        )
        return result

    @property
    def curation_reset_running(self) -> bool:
        return self._curation_reset_running

    @property
    def page(self) -> int:
        return self._page

    @property
    def page_size(self) -> int:
        return self._page_size

    @property
    def total(self) -> int:
        return self._total

    @property
    def has_previous(self) -> bool:
        return self._has_previous

    @property
    def has_next(self) -> bool:
        return self._has_next

    def refresh(self) -> None:
        self._load_page(include_snapshot=True)

    def request_shutdown(self) -> None:
        self._shutdown_requested = True
        self._refresh_generation += 1

    def set_filters(self, status: str, category: str) -> None:
        next_status = status.strip().lower()
        next_category = category.strip().lower()
        if (
            next_status == self._status_filter
            and next_category == self._category_filter
            and self._page == 1
        ):
            return
        self._status_filter = next_status
        self._category_filter = next_category
        self._load_page(include_snapshot=False, requested_page=1)

    def previous_page(self) -> None:
        if not self._has_previous or self._page <= 1:
            return
        self._load_page(
            include_snapshot=False,
            requested_page=self._page - 1,
        )

    def next_page(self) -> None:
        if not self._has_next:
            return
        self._load_page(
            include_snapshot=False,
            requested_page=self._page + 1,
        )

    def _load_page(
        self,
        *,
        include_snapshot: bool,
        requested_page: int | None = None,
    ) -> None:
        if self._shutdown_requested:
            return
        self._refresh_generation += 1
        generation = self._refresh_generation
        token = f"memory-refresh:{generation}:{uuid4().hex}"
        status = self._status_filter
        category = self._category_filter
        page = max(1, requested_page or self._page)
        page_size = self._page_size

        def load() -> dict[str, object]:
            result: dict[str, object] = {
                "page": self._runtime.memory_items_page(
                    status=status,
                    category=category,
                    page=page,
                    page_size=page_size,
                )
            }
            if include_snapshot:
                result["snapshot"] = self._runtime.memory_snapshot()
                result["curation_recovery"] = (
                    self._runtime.conversation_curation_recovery()
                )
            return result

        self._start_task(
            token,
            load,
            lambda result, generation=generation: self._finish_refresh(generation, result),
        )

    def create(self, category: str, content: str, scope_kind: str = "global") -> str:
        text = content.strip()
        if not text:
            return ""
        request_id = uuid4().hex
        self._memory_action(
            lambda: self._runtime.create_memory_item(
                category=category,
                content=text,
                scope_kind=scope_kind,
            ),
            lambda result: self._translator().t(
                "memory.written", memory_id=str(result or "")
            ),
            finished=lambda ok, error: (
                self._create_finished(request_id, ok, error)
                if self._create_finished is not None
                else None
            ),
        )
        return request_id

    def confirm(self, memory_id: str) -> None:
        self._memory_action(
            lambda: self._require_change(
                self._runtime.confirm_memory_item(memory_id), memory_id
            ),
            lambda _result: self._translator().t(
                "memory.confirmed", memory_id=memory_id
            ),
        )

    def archive(self, memory_id: str) -> None:
        self._memory_action(
            lambda: self._require_change(
                self._runtime.archive_memory_item(memory_id), memory_id
            ),
            lambda _result: self._translator().t(
                "memory.archived", memory_id=memory_id
            ),
        )

    def update(
        self,
        memory_id: str,
        content: str,
        scope_kind: str | None = None,
    ) -> None:
        self._memory_action(
            lambda: self._require_change(
                self._runtime.update_memory_item_content(
                    memory_id,
                    content.strip(),
                    scope_kind=scope_kind,
                ),
                memory_id,
            ),
            lambda _result: self._translator().t(
                "memory.updated", memory_id=memory_id
            ),
        )

    def confirm_all(self) -> None:
        self._memory_action(
            self._runtime.confirm_pending_memory_items,
            lambda result: self._translator().t(
                "memory.confirmed_count",
                count=len(result) if isinstance(result, list) else 0,
            ),
        )

    def archive_all(self) -> None:
        self._memory_action(
            self._runtime.archive_pending_memory_items,
            lambda result: self._translator().t(
                "memory.archived_count",
                count=len(result) if isinstance(result, list) else 0,
            ),
        )

    def rebuild_index(self) -> None:
        self._memory_action(
            self._runtime.rebuild_memory_index,
            lambda result: self._translator().t(
                "memory.rebuilt", count=int(result or 0)
            ),
        )

    def reset_conversation_curation(self) -> None:
        if self._shutdown_requested or self._curation_reset_running:
            return
        self._curation_reset_running = True
        self._emit_changed()
        try:
            self._memory_action(
                self._runtime.reset_conversation_curation_state,
                lambda result: self._translator().t(
                    "memory.curation_recovery.success",
                    archive=(
                        str(result)
                        or self._translator().t(
                            "memory.curation_recovery.no_archive"
                        )
                    ),
                ),
                finished=self._finish_curation_reset,
            )
        except Exception:
            self._curation_reset_running = False
            self._emit_changed()
            raise

    def _finish_curation_reset(self, ok: bool, _error: str) -> None:
        self._curation_reset_running = False
        self._emit_changed()
        if ok:
            self.refresh()

    def _finish_refresh(self, generation: int, result: object) -> None:
        if (
            self._shutdown_requested
            or generation != self._refresh_generation
            or not isinstance(result, dict)
        ):
            return
        snapshot = result.get("snapshot")
        curation_recovery = result.get("curation_recovery")
        page = result.get("page")
        if isinstance(snapshot, dict):
            self._snapshot = {
                str(key): readable_memory_text(str(value or ""))
                for key, value in snapshot.items()
            }
        if isinstance(curation_recovery, dict):
            reason_codes = curation_recovery.get("reason_codes")
            self._curation_recovery = {
                "required": bool(curation_recovery.get("required")),
                "count": _nonnegative_int(curation_recovery.get("count")),
                "reason_codes": (
                    [
                        str(reason)
                        for reason in reason_codes
                        if str(reason).strip()
                    ]
                    if isinstance(reason_codes, list)
                    else []
                ),
            }
        page_result = page if isinstance(page, dict) else {}
        items = page_result.get("items")
        self._items = (
            [self._decorate_item(item) for item in items if isinstance(item, dict)]
            if isinstance(items, list)
            else []
        )
        self._page = _positive_int(page_result.get("page"), self._page)
        self._page_size = _positive_int(
            page_result.get("page_size"),
            MEMORY_PAGE_SIZE,
        )
        self._total = _nonnegative_int(page_result.get("total"))
        self._has_previous = bool(page_result.get("has_previous"))
        self._has_next = bool(page_result.get("has_next"))
        self._emit_changed()

    def _decorate_item(self, raw: dict[str, object]) -> dict[str, object]:
        item = dict(raw)
        tr = self._translator()
        category = str(item.get("category") or "")
        status = str(item.get("status") or "")
        item["category_label"] = tr.t(f"main.memory.{category}") if category else ""
        item["status_label"] = {
            "active": tr.t("memory.status_active"),
            "pending": tr.t("memory.status_pending"),
            "archived": tr.t("memory.status_archived"),
        }.get(status, status)
        item["display_time"] = str(item.get("updated_at") or item.get("created_at") or "")
        item["preview"] = memory_item_preview(str(item.get("content") or ""))
        item["detail"] = format_memory_item_detail(item, tr.t)
        return item

    def _memory_action(
        self,
        work: Any,
        success_message: Any,
        *,
        finished: Callable[[bool, str], None] | None = None,
    ) -> None:
        if self._shutdown_requested:
            return
        token = f"memory:{uuid4().hex}"

        def guarded_work() -> dict[str, object]:
            try:
                return {"ok": True, "value": work()}
            except Exception as exc:
                return {
                    "ok": False,
                    "error": str(exc).strip() or type(exc).__name__,
                }

        def complete(raw_result: object) -> None:
            if self._shutdown_requested:
                return
            result = raw_result if isinstance(raw_result, dict) else {}
            if not bool(result.get("ok")):
                error = str(result.get("error") or self._translator().t("common.error"))
                self._show_toast(
                    "error",
                    self._translator().t("memory.title"),
                    error,
                )
                if finished is not None:
                    finished(False, error)
                return
            value = result.get("value")
            message = (
                success_message(value)
                if callable(success_message)
                else str(success_message)
            )
            self._show_toast(
                "success",
                self._translator().t("memory.title"),
                message,
            )
            if finished is not None:
                finished(True, "")

        self._start_task(token, guarded_work, complete)

    @staticmethod
    def _require_change(result: bool, memory_id: str) -> bool:
        if not result:
            raise RuntimeError(f"Memory item was not changed: {memory_id}")
        return True


def _positive_int(value: object, default: int) -> int:
    try:
        parsed = int(str(value))
    except (TypeError, ValueError, OverflowError):
        return max(1, default)
    return max(1, parsed)


def _nonnegative_int(value: object) -> int:
    try:
        parsed = int(str(value))
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, parsed)
