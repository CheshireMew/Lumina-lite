from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from lumina_lite.companion.runtime_contracts import ConversationRuntimePort
from lumina_lite.desktop import presentation
from lumina_lite.desktop.i18n import Translator
from lumina_lite.desktop.message_store import ConversationTranscriptStore

HISTORY_PAGE_TURNS = 30
logger = logging.getLogger("lumina_lite.desktop.conversation")


class ConversationTimeline:
    """Owns transcript correlation, history pagination, and date browsing."""

    def __init__(
        self,
        *,
        runtime: ConversationRuntimePort,
        translator: Callable[[], Translator],
        character_name: Callable[[], str],
        turn_running: Callable[[], bool],
        is_task_running: Callable[[str], bool],
        start_task: Callable[[str, Any, Any], None],
        show_toast: Callable[[str, str, str], None],
        emit_messages_changed: Callable[[], None],
        emit_history_changed: Callable[[], None],
    ) -> None:
        self._runtime = runtime
        self._translator = translator
        self._character_name = character_name
        self._turn_running = turn_running
        self._is_task_running = is_task_running
        self._start_task = start_task
        self._show_toast = show_toast
        self._emit_history_changed = emit_history_changed
        self._messages = ConversationTranscriptStore(emit_messages_changed)
        self._view_date = ""
        self._latest_oldest_time = ""
        self._latest_history_exhausted = False
        self._date_next_before = ""
        self._date_history_exhausted = True
        self._history_dates: list[str] = []
        self._refresh_generation = 0
        self._latest_generation = 0
        self._pending_terminal_turn_ids: set[str] = set()
        self._shutdown_requested = False

    @property
    def messages(self) -> list[dict[str, str]]:
        return self._messages.snapshot()

    @property
    def view_date(self) -> str:
        return self._view_date

    @property
    def viewing_history(self) -> bool:
        return bool(self._view_date)

    @property
    def has_earlier_history(self) -> bool:
        if self.viewing_history:
            return bool(self._date_next_before) and not self._date_history_exhausted
        return (
            bool(self._latest_oldest_time)
            and not self._latest_history_exhausted
        )

    @property
    def history_dates(self) -> list[str]:
        return list(self._history_dates)

    def append_message(
        self,
        speaker: str,
        content: str,
        role: str,
        *,
        state: str = "",
        message_id: str = "",
        turn_id: str = "",
    ) -> None:
        self._messages.append(
            speaker=speaker,
            content=content,
            role=role,
            state=state,
            message_id=message_id,
            turn_id=turn_id,
        )

    def replace_assistant_message(self, message_id: str, content: str) -> None:
        if not content:
            return
        if not message_id:
            logger.error("ASSISTANT MESSAGE EVENT MISSING message_id")
            return
        if not self._messages.update_assistant(message_id, content):
            logger.error(
                "ASSISTANT MESSAGE EVENT HAS UNKNOWN message_id | message_id=%s",
                message_id,
            )

    def remove_pending_assistant(self, turn_id: str) -> None:
        if not turn_id:
            logger.error("TURN EVENT MISSING turn_id WHILE CLEARING PENDING ASSISTANT")
            return
        self._messages.remove_pending_assistant(turn_id)

    def load_latest(self) -> None:
        if self._shutdown_requested:
            return
        self._refresh_generation += 1
        self._view_date = ""
        self._reset_date_pagination()
        self._messages.show_latest()
        self._emit_history_changed()
        self._latest_generation += 1
        generation = self._latest_generation
        self._start_task(
            f"history-latest:{generation}",
            lambda: self._runtime.recent_history(HISTORY_PAGE_TURNS),
            lambda result, generation=generation: self._finish_latest(
                generation, result
            ),
        )

    def return_to_latest_for_new_turn(self) -> None:
        """Leave archive browsing synchronously without racing a live turn."""

        self._refresh_generation += 1
        self._view_date = ""
        self._reset_date_pagination()
        self._messages.show_latest()
        self._emit_history_changed()

    def reconcile_finished_turn(self, turn_id: str) -> None:
        if self._shutdown_requested:
            return
        target = turn_id.strip()
        if not target:
            logger.error("TURN EVENT MISSING turn_id WHILE RECONCILING HISTORY")
            return
        self._pending_terminal_turn_ids.add(target)
        self._start_reconcile()

    def load_earlier(self) -> None:
        if self._shutdown_requested:
            return
        if self.viewing_history:
            self._load_earlier_date()
            return
        if (
            self._latest_history_exhausted
            or not self._latest_oldest_time
            or self._is_task_running("history-earlier")
        ):
            return
        cursor = self._latest_oldest_time
        generation = self._refresh_generation
        self._start_task(
            "history-earlier",
            lambda: self._runtime.recent_history(HISTORY_PAGE_TURNS, before=cursor),
            lambda result, generation=generation: self._finish_earlier(
                generation,
                cursor,
                result,
            ),
        )

    def refresh_dates(self) -> None:
        if self._shutdown_requested:
            return
        if not self._is_task_running("history-dates"):
            self._start_task(
                "history-dates",
                self._runtime.history_dates,
                self._finish_dates,
            )

    def show_date(self, day: str) -> None:
        if self._shutdown_requested:
            return
        self._refresh_generation += 1
        generation = self._refresh_generation
        self._start_task(
            f"history-date:{generation}:{day}",
            lambda: self._runtime.history_for_date(
                day,
                limit=HISTORY_PAGE_TURNS,
            ),
            lambda result, generation=generation: self._finish_date(
                generation, day, result
            ),
        )

    def show_search_result(self, turn: dict[str, object]) -> None:
        """Show the exact persisted turn selected from full-text search."""

        if self._shutdown_requested:
            return
        self._refresh_generation += 1
        created_at = str(turn.get("time") or "")
        self._view_date = created_at[:10] or self._translator().t(
            "history.search.result"
        )
        self._messages.show_archive(self._turn_messages([turn]))
        self._reset_date_pagination()
        self._emit_history_changed()

    def clear(self) -> bool:
        if (
            self._shutdown_requested
            or self._turn_running()
            or self._is_task_running("history-clear")
        ):
            return False
        self._refresh_generation += 1
        generation = self._refresh_generation
        self._start_task(
            "history-clear",
            self._runtime.clear_conversation_history,
            lambda result, generation=generation: self._finish_clear(
                generation, result
            ),
        )
        return True

    def request_shutdown(self) -> None:
        self._shutdown_requested = True
        self._refresh_generation += 1
        self._latest_generation += 1
        self._pending_terminal_turn_ids.clear()

    def _finish_latest(self, generation: int, result: object) -> None:
        if self._shutdown_requested or generation != self._latest_generation:
            return
        turns = result if isinstance(result, list) else []
        self._messages.replace_latest_history(self._turn_messages(turns))
        self._set_latest_pagination(turns)
        self._emit_history_changed()

    def _finish_earlier(
        self,
        generation: int,
        cursor: str,
        result: object,
    ) -> None:
        if (
            self._shutdown_requested
            or generation != self._refresh_generation
            or self._view_date
            or cursor != self._latest_oldest_time
        ):
            return
        turns = result if isinstance(result, list) else []
        if not turns:
            self._latest_history_exhausted = True
            self._emit_history_changed()
            return
        self._messages.prepend_latest_history(self._turn_messages(turns))
        self._latest_oldest_time = str(
            turns[0].get("time") or self._latest_oldest_time
        )
        self._latest_history_exhausted = len(turns) < HISTORY_PAGE_TURNS
        self._emit_history_changed()

    def _finish_dates(self, result: object) -> None:
        if self._shutdown_requested:
            return
        self._history_dates = (
            [str(value) for value in result] if isinstance(result, list) else []
        )
        self._emit_history_changed()

    def _finish_date(self, generation: int, day: str, result: object) -> None:
        if self._shutdown_requested or generation != self._refresh_generation:
            return
        page = result if isinstance(result, dict) else {}
        raw_items = page.get("items")
        turns = (
            [item for item in raw_items if isinstance(item, dict)]
            if isinstance(raw_items, list)
            else []
        )
        if not turns:
            return
        self._view_date = day
        self._messages.show_archive(self._turn_messages(turns))
        self._set_date_pagination(page)
        self._emit_history_changed()

    def _load_earlier_date(self) -> None:
        if (
            self._shutdown_requested
            or not self._view_date
            or self._date_history_exhausted
            or not self._date_next_before
            or self._is_task_running("history-date-earlier")
        ):
            return
        day = self._view_date
        cursor = self._date_next_before
        generation = self._refresh_generation
        self._start_task(
            "history-date-earlier",
            lambda: self._runtime.history_for_date(
                day,
                limit=HISTORY_PAGE_TURNS,
                before=cursor,
            ),
            lambda result, generation=generation: self._finish_date_earlier(
                generation,
                day,
                cursor,
                result,
            ),
        )

    def _finish_date_earlier(
        self,
        generation: int,
        day: str,
        cursor: str,
        result: object,
    ) -> None:
        if (
            self._shutdown_requested
            or generation != self._refresh_generation
            or day != self._view_date
            or cursor != self._date_next_before
        ):
            return
        page = result if isinstance(result, dict) else {}
        raw_items = page.get("items")
        turns = (
            [item for item in raw_items if isinstance(item, dict)]
            if isinstance(raw_items, list)
            else []
        )
        if turns:
            self._messages.prepend_archive_history(self._turn_messages(turns))
        self._set_date_pagination(page)
        self._emit_history_changed()

    def _finish_clear(self, generation: int, result: object) -> None:
        if self._shutdown_requested or generation != self._refresh_generation:
            return
        cleared_turns = int(str(result))
        self._view_date = ""
        self._reset_date_pagination()
        self._messages.clear()
        self._latest_oldest_time = ""
        self._latest_history_exhausted = True
        self._pending_terminal_turn_ids.clear()
        self._history_dates = []
        self._emit_history_changed()
        tr = self._translator()
        self._show_toast(
            "success",
            tr.t("settings.clear_history"),
            tr.t("settings.clear_history.success", count=cleared_turns),
        )

    def _turn_messages(
        self, turns: list[dict[str, object]]
    ) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = []
        for turn in turns:
            created_at = str(turn.get("time") or "")
            turn_id = str(turn.get("id") or "")
            user_message = str(turn.get("user_message") or "").strip()
            assistant_message = str(turn.get("assistant_message") or "").strip()
            status = str(turn.get("status") or "completed").strip().lower()
            if user_message:
                messages.append(
                    {
                        "speaker": self._translator().t("main.you"),
                        "content": user_message,
                        "role": "user",
                        "time": created_at,
                        "turn_id": turn_id,
                    }
                )
            if assistant_message:
                messages.append(
                    {
                        "speaker": self._character_name(),
                        "content": assistant_message,
                        "role": "assistant",
                        "time": created_at,
                        "turn_id": turn_id,
                    }
                )
            if status in {"failed", "interrupted"}:
                failure = turn.get("failure")
                failure_payload = failure if isinstance(failure, dict) else {}
                messages.append(
                    {
                        "speaker": self._translator().t("main.system"),
                        "content": self._terminal_turn_text(
                            status,
                            str(failure_payload.get("kind") or ""),
                        ),
                        "role": "system",
                        "time": created_at,
                        "turn_id": turn_id,
                    }
                )
        return messages

    def _start_reconcile(self) -> None:
        if (
            self._shutdown_requested
            or not self._pending_terminal_turn_ids
            or self._is_task_running("history-reconcile")
        ):
            return
        limit = HISTORY_PAGE_TURNS + len(self._pending_terminal_turn_ids)
        self._latest_generation += 1
        generation = self._latest_generation
        self._start_task(
            "history-reconcile",
            lambda: self._runtime.recent_history(limit),
            lambda result, generation=generation, limit=limit: self._finish_reconcile(
                generation,
                limit,
                result,
            ),
        )

    def _finish_reconcile(
        self,
        generation: int,
        requested_limit: int,
        result: object,
    ) -> None:
        if self._shutdown_requested:
            return
        if generation != self._latest_generation:
            self._start_reconcile()
            return
        turns = result if isinstance(result, list) else []
        terminal_ids = {
            str(turn.get("id") or "")
            for turn in turns
            if str(turn.get("status") or "completed").strip().lower()
            in {"completed", "failed", "interrupted"}
        }
        reconciled_ids = self._pending_terminal_turn_ids & terminal_ids
        latest_turns = turns[-HISTORY_PAGE_TURNS:]
        self._messages.reconcile_latest_history(
            self._turn_messages(latest_turns),
            terminal_turn_ids=reconciled_ids,
        )
        self._pending_terminal_turn_ids.difference_update(reconciled_ids)
        self._set_latest_pagination(
            latest_turns,
            exhausted=len(turns) < requested_limit,
        )
        self._emit_history_changed()
        if reconciled_ids:
            self._start_reconcile()
        elif self._pending_terminal_turn_ids:
            logger.error(
                "FINISHED TURN NOT FOUND IN PERSISTED HISTORY | turn_ids=%s",
                ",".join(sorted(self._pending_terminal_turn_ids)),
            )

    def _set_latest_pagination(
        self,
        turns: list[dict[str, object]],
        *,
        exhausted: bool | None = None,
    ) -> None:
        self._latest_oldest_time = (
            str(turns[0].get("time") or "") if turns else ""
        )
        self._latest_history_exhausted = (
            len(turns) < HISTORY_PAGE_TURNS
            if exhausted is None
            else exhausted
        )

    def _set_date_pagination(self, page: dict[str, object]) -> None:
        self._date_next_before = str(page.get("next_before") or "")
        self._date_history_exhausted = not bool(page.get("has_more"))
        if self._date_history_exhausted:
            self._date_next_before = ""

    def _reset_date_pagination(self) -> None:
        self._date_next_before = ""
        self._date_history_exhausted = True

    def _terminal_turn_text(self, status: str, kind: str) -> str:
        tr = self._translator()
        if status == "failed":
            return presentation.turn_failure_text({"kind": kind}, tr)
        key = {
            "application_restart": "history.turn_interrupted.restart",
            "incomplete_turn": "history.turn_interrupted.incomplete",
        }.get(kind, "history.turn_interrupted.default")
        return tr.t(key)
