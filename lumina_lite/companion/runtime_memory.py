from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from lumina_lite.companion.role.state_store import (
    character_state_markdown,
    relationship_state_markdown,
)
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.memory.conversation_curation_state import (
    CorruptConversationCurationStateError,
)
from lumina_lite.memory.conversation_curator import (
    CONVERSATION_CURATION_BATCH_SIZE,
    ConversationCurator,
)
from lumina_lite.observability import (
    ObservabilityContext,
    current_observability_context,
    new_trace_id,
    observability_scope,
)
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

logger = logging.getLogger("lumina_lite.runtime.memory")


class RuntimeMemoryController:
    """Owns memory operations and the asynchronous curation lifecycle."""

    def __init__(
        self,
        *,
        services: Callable[[], RuntimeServiceGraph],
        context_factory: Callable[[], CompanionContext],
        shutdown_event: threading.Event,
        session_id: str,
        turn_lock: threading.RLock,
        service_graph_lock: Any,
        cancel_curation_llm: Callable[[], object],
        foreground_turn_active: Callable[[], bool],
        background_tasks_active: Callable[[], bool],
        task_resume_hint: Callable[[], str],
    ) -> None:
        self._services = services
        self._context_factory = context_factory
        self._shutdown_event = shutdown_event
        self._session_id = session_id
        self._turn_lock = turn_lock
        self._service_graph_lock = service_graph_lock
        self._cancel_curation_llm = cancel_curation_llm
        self._foreground_turn_active = foreground_turn_active
        self._background_tasks_active = background_tasks_active
        self._task_resume_hint = task_resume_hint
        self._curation_lock = threading.Lock()
        self._curation_thread: threading.Thread | None = None
        self._curation_force_requested = False
        self._curation_cancel_event = threading.Event()
        self._service_change_paused = False

    def request_shutdown(self) -> None:
        self._curation_cancel_event.set()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        with self._curation_lock:
            thread = self._curation_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(
                timeout=deadline.remaining_milliseconds() / 1000
            )
        still_running = bool(thread is not None and thread.is_alive())
        with self._curation_lock:
            if not still_running and self._curation_thread is thread:
                self._curation_thread = None
                self._curation_force_requested = False
        return ShutdownReport(
            ("conversation-curator",) if still_running else ()
        )

    def stop_curation(self, *, require_stopped: bool = False) -> bool:
        self._curation_cancel_event.set()
        with self._curation_lock:
            thread = self._curation_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
        still_running = bool(thread is not None and thread.is_alive())
        with self._curation_lock:
            if not still_running and self._curation_thread is thread:
                self._curation_thread = None
                self._curation_force_requested = False
        if still_running and require_stopped:
            raise RuntimeError("Memory curation did not stop before the service change.")
        return not still_running

    def pause_curation_for_service_change(self) -> None:
        with self._curation_lock:
            self._service_change_paused = True
        try:
            self.stop_curation(require_stopped=True)
        except Exception:
            self.finish_service_change()
            raise

    def finish_service_change(self) -> None:
        with self._curation_lock:
            self._service_change_paused = False
            self._curation_cancel_event.clear()
        try:
            self.schedule_curation(force=True)
        except Exception:
            logger.exception(
                "Failed to resume memory curation after a service change"
            )

    def pause_for_foreground_turn(self) -> None:
        with self._curation_lock:
            thread = self._curation_thread
        if thread is None or not thread.is_alive():
            return
        self._curation_cancel_event.set()
        self._cancel_curation_llm()
        self.stop_curation(require_stopped=True)

    def schedule_curation(self, *, force: bool = False) -> None:
        with self._service_graph_lock:
            if self._shutdown_event.is_set() or self._foreground_turn_active():
                return
            with self._curation_lock:
                if self._service_change_paused:
                    return
            curator = self._services().conversation_curator
            try:
                pending_turns = curator.pending_turn_count()
            except CorruptConversationCurationStateError:
                logger.exception(
                    "Memory curation is disabled until its corrupt cursor is "
                    "explicitly reset"
                )
                return
            if not force and pending_turns < CONVERSATION_CURATION_BATCH_SIZE:
                return
            if force and pending_turns == 0:
                return
            with self._curation_lock:
                if self._service_change_paused:
                    return
                thread = self._curation_thread
                if thread is not None and thread.is_alive():
                    self._curation_force_requested = (
                        self._curation_force_requested or force
                    )
                    return
                self._curation_cancel_event.clear()
                self._curation_force_requested = False
                context = self._context_factory()
                thread = threading.Thread(
                    target=self._curation_worker,
                    args=(curator, context, force),
                    daemon=True,
                    name="lumina-conversation-curator",
                )
                self._curation_thread = thread
                thread.start()

    def memory_snapshot(self) -> dict[str, str]:
        with self._service_graph_lock:
            services = self._services()
            pack = services.memory.build_memory_context_pack(
                "",
                workspace_root=services.agent_runtime.workspace_root,
            )
            role_state = services.role_harness.state_store.read()
            return {
                "context": pack.full_text(),
                "user_profile": pack.user_profile,
                "character_state": character_state_markdown(role_state),
                "role_state": json.dumps(role_state.to_dict(), ensure_ascii=False),
                "relationship": pack.relationship,
                "relationship_summary": pack.relationship_summary,
                "relationship_state": relationship_state_markdown(role_state),
                "episodes": pack.episodes,
                "recent_episodes": pack.recent_episodes,
                "open_loops": pack.open_loops,
                "session_resume_hint": self._task_resume_hint() or pack.session_resume_hint(),
            }

    def conversation_curation_recovery(self) -> dict[str, object]:
        with self._service_graph_lock:
            issues = (
                self._services()
                .conversation_curator
                .storage_corruption_status()
            )
            return {
                "required": bool(issues),
                "count": len(issues),
                "reason_codes": sorted(
                    {
                        str(issue.get("reason_code") or "unknown")
                        for issue in issues
                    }
                ),
            }

    def reset_conversation_curation_state(self) -> str:
        if self._background_tasks_active():
            raise RuntimeError(
                "Memory organization progress cannot be reset while a "
                "background task is active."
            )
        if not self._turn_lock.acquire(blocking=False):
            raise RuntimeError(
                "Memory organization progress cannot be reset while a turn "
                "is running."
            )
        archived_path: Path | None = None
        try:
            with self._service_graph_lock:
                if not (
                    self._services()
                    .conversation_curator
                    .storage_corruption_status()
                ):
                    return ""
            self._cancel_curation_llm()
            self.stop_curation(require_stopped=True)
            with self._service_graph_lock:
                curator = self._services().conversation_curator
                archived_path = curator.reset_state()
        finally:
            self._turn_lock.release()
        self.schedule_curation(force=True)
        return archived_path.name if archived_path is not None else ""

    def recent_history(
        self,
        limit: int = 50,
        *,
        before: str | None = None,
    ) -> list[dict[str, object]]:
        with self._service_graph_lock:
            return self._services().memory.list_recent_turns(limit, before=before)

    def search_history(
        self,
        query: str,
        *,
        limit: int = 50,
        filters: dict[str, str] | None = None,
    ) -> list[dict[str, object]]:
        with self._service_graph_lock:
            return self._services().memory.search_history_turns(
                query,
                limit,
                **dict(filters or {}),
            )

    def history_dates(self) -> list[str]:
        with self._service_graph_lock:
            return self._services().memory.history_dates()

    def history_for_date(
        self,
        day: str,
        *,
        limit: int,
        before: str | None = None,
    ) -> dict[str, object]:
        with self._service_graph_lock:
            return self._services().memory.history_for_date(
                day,
                limit=limit,
                before=before,
            )

    def history_archive_directory(self) -> str:
        with self._service_graph_lock:
            return self._services().memory.history_archive_directory()

    def clear_conversation_history(self) -> int:
        if self._background_tasks_active():
            raise RuntimeError(
                "Conversation history cannot be cleared while a background task is active."
            )
        if not self._turn_lock.acquire(blocking=False):
            raise RuntimeError(
                "Conversation history cannot be cleared while a turn is running."
            )
        try:
            self._cancel_curation_llm()
            self.stop_curation(require_stopped=True)
            with self._service_graph_lock:
                services = self._services()
                cleared = services.memory.clear_history()
                services.conversation_curator.reset_state()
                return cleared
        finally:
            self._turn_lock.release()

    def memory_items_page(
        self,
        *,
        status: str = "",
        category: str = "",
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, object]:
        with self._service_graph_lock:
            return self._services().memory.memory_items_page(
                status=status,
                category=category,
                page=page,
                page_size=page_size,
            )

    def create_memory_item(
        self,
        *,
        category: str,
        content: str,
        scope_kind: str = "global",
    ) -> str:
        with self._operation_scope("memory_create"):
            with self._service_graph_lock:
                services = self._services()
                return services.memory.create_memory_item(
                    category=category,
                    content=content,
                    source="control_window",
                    scope_kind=scope_kind,
                    workspace_root=services.agent_runtime.workspace_root,
                )

    def archive_memory_item(self, memory_id: str) -> bool:
        with self._operation_scope("memory_archive"):
            with self._service_graph_lock:
                return self._services().memory.archive_memory_item(
                    memory_id, source="control_window"
                )

    def confirm_memory_item(self, memory_id: str) -> bool:
        with self._operation_scope("memory_confirm"):
            with self._service_graph_lock:
                return self._services().memory.confirm_memory_item(
                    memory_id, source="control_window"
                )

    def confirm_pending_memory_items(self) -> list[dict[str, object]]:
        with self._operation_scope("memory_confirm_all"):
            with self._service_graph_lock:
                return self._services().memory.confirm_pending_memories()

    def archive_pending_memory_items(self) -> list[dict[str, object]]:
        with self._operation_scope("memory_archive_all"):
            with self._service_graph_lock:
                return self._services().memory.archive_pending_memories()

    def update_memory_item_content(
        self,
        memory_id: str,
        content: str,
        *,
        scope_kind: str | None = None,
    ) -> bool:
        with self._operation_scope("memory_update"):
            with self._service_graph_lock:
                services = self._services()
                return services.memory.update_memory_item_content(
                    memory_id,
                    content,
                    source="control_window",
                    scope_kind=scope_kind,
                    workspace_root=services.agent_runtime.workspace_root,
                )

    def rebuild_memory_index(self) -> int:
        with self._operation_scope("memory_index_rebuild"):
            with self._service_graph_lock:
                return self._services().memory.rebuild_index()

    def _curation_worker(
        self,
        curator: ConversationCurator,
        context: CompanionContext,
        force: bool,
    ) -> None:
        worker = threading.current_thread()
        try:
            next_force = force
            while not self._curation_should_stop():
                curator.process_available(
                    context,
                    force=next_force,
                    should_stop=self._curation_should_stop,
                )
                with self._curation_lock:
                    if self._curation_should_stop():
                        self._curation_thread = None
                        self._curation_force_requested = False
                        return
                    if self._curation_force_requested:
                        self._curation_force_requested = False
                        next_force = True
                        continue
                    self._curation_thread = None
                    return
        except Exception:
            logger.exception(
                "Memory curation worker failed; pending turns remain "
                "available for the next scheduled retry"
            )
        finally:
            with self._curation_lock:
                if self._curation_thread is worker:
                    self._curation_thread = None
                    self._curation_force_requested = False

    def _curation_should_stop(self) -> bool:
        return self._shutdown_event.is_set() or self._curation_cancel_event.is_set()

    def _operation_scope(
        self,
        operation: str,
    ) -> AbstractContextManager[ObservabilityContext]:
        current_trace = current_observability_context()
        return observability_scope(
            trace_id=current_trace.trace_id or new_trace_id("trace_memory"),
            session_id=self._session_id,
            operation=operation,
        )
