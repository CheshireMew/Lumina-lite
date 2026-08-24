from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from lumina_lite.atomic_io import atomic_write_text
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.memory.storage_boundaries import (
    MIB,
    StorageBoundaryError,
    ensure_payload_within_boundary,
    read_bounded_bytes,
)

CONTINUITY_SCHEMA_VERSION = 1
CONTINUITY_HEADER_PREFIX = "<!-- lumina-continuity-v1\n"
CONTINUITY_HEADER_SUFFIX = "\n-->"
MAX_CONTINUITY_FILE_BYTES = 4 * MIB
MAX_COMMITMENTS = 2_000
MAX_REVIEWS = 260
MAX_DELIVERIES = 1_000
MAX_TITLE_CHARACTERS = 240
MAX_NOTES_CHARACTERS = 8_000
MAX_REVIEW_CHARACTERS = 24_000

CommitmentStatus = Literal["active", "completed", "archived"]
Recurrence = Literal["none", "daily", "weekly", "monthly"]
DeliveryStatus = Literal[
    "staged",
    "enriched",
    "history_committed",
    "presented",
]
DeliveryKind = Literal["reminder", "check_in", "weekly_review", "welcome_back"]
ReviewStatus = Literal["pending", "confirmed", "archived"]

_DELIVERY_ORDER: dict[DeliveryStatus, int] = {
    "staged": 0,
    "enriched": 1,
    "history_committed": 2,
    "presented": 3,
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(value: datetime | None = None) -> str:
    candidate = value or utc_now()
    if candidate.tzinfo is None or candidate.utcoffset() is None:
        raise ValueError("timezone_aware_datetime_required")
    return candidate.astimezone(timezone.utc).isoformat()


def parse_datetime(value: str, *, field_name: str, optional: bool = True) -> datetime | None:
    text = str(value or "").strip()
    if not text and optional:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"invalid_{field_name}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"invalid_{field_name}")
    return parsed.astimezone(timezone.utc)


def _bounded_text(value: object, *, field_name: str, limit: int, required: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"invalid_{field_name}")
    text = value.strip()
    if required and not text:
        raise ValueError(f"{field_name}_required")
    if len(text) > limit:
        raise ValueError(f"{field_name}_too_long")
    return text


def _clock(value: str, *, field_name: str) -> str:
    text_value = str(value or "").strip()
    try:
        parsed = time.fromisoformat(text_value)
    except ValueError as exc:
        raise ValueError(f"invalid_{field_name}") from exc
    if parsed.second or parsed.microsecond:
        raise ValueError(f"invalid_{field_name}")
    return parsed.strftime("%H:%M")


@dataclass(frozen=True, slots=True)
class ContinuitySettings:
    proactive_enabled: bool = False
    desktop_notifications: bool = True
    proactive_tts: bool = False
    quiet_start: str = "22:00"
    quiet_end: str = "08:00"
    max_proactive_per_day: int = 2
    check_in_after_hours: int = 24
    welcome_back_after_hours: int = 8
    weekly_review_enabled: bool = True
    weekly_review_day: int = 6
    weekly_review_hour: int = 18

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "quiet_start",
            _clock(self.quiet_start, field_name="quiet_start"),
        )
        object.__setattr__(
            self,
            "quiet_end",
            _clock(self.quiet_end, field_name="quiet_end"),
        )
        if not 0 <= self.max_proactive_per_day <= 12:
            raise ValueError("invalid_max_proactive_per_day")
        if not 1 <= self.check_in_after_hours <= 24 * 30:
            raise ValueError("invalid_check_in_after_hours")
        if not 1 <= self.welcome_back_after_hours <= 24 * 90:
            raise ValueError("invalid_welcome_back_after_hours")
        if not 0 <= self.weekly_review_day <= 6:
            raise ValueError("invalid_weekly_review_day")
        if not 0 <= self.weekly_review_hour <= 23:
            raise ValueError("invalid_weekly_review_hour")

    def to_dict(self) -> dict[str, object]:
        return {
            field_name: getattr(self, field_name)
            for field_name in self.__dataclass_fields__
        }

    @classmethod
    def from_dict(cls, value: object) -> ContinuitySettings:
        raw = value if isinstance(value, dict) else {}
        fields = cls.__dataclass_fields__
        unknown = set(raw) - set(fields)
        if unknown:
            raise ValueError("unknown_continuity_setting")
        defaults = cls()
        values: dict[str, object] = {}
        for name in fields:
            candidate = raw.get(name, getattr(defaults, name))
            default = getattr(defaults, name)
            if type(candidate) is not type(default):
                raise ValueError(f"invalid_{name}")
            values[name] = candidate
        return cls(**values)

    def is_quiet(self, value: datetime) -> bool:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timezone_aware_datetime_required")
        local_clock = value.astimezone().time().replace(second=0, microsecond=0)
        start = time.fromisoformat(self.quiet_start)
        end = time.fromisoformat(self.quiet_end)
        if start == end:
            return False
        if start < end:
            return start <= local_clock < end
        return local_clock >= start or local_clock < end


@dataclass(frozen=True, slots=True)
class Commitment:
    commitment_id: str
    title: str
    notes: str = ""
    status: CommitmentStatus = "active"
    due_at: str = ""
    remind_at: str = ""
    recurrence: Recurrence = "none"
    source_turn_id: str = ""
    workspace_scope_key: str = "global"
    created_at: str = ""
    updated_at: str = ""
    completed_at: str = ""
    last_notified_at: str = ""

    def __post_init__(self) -> None:
        _bounded_text(
            self.commitment_id,
            field_name="commitment_id",
            limit=96,
            required=True,
        )
        object.__setattr__(
            self,
            "title",
            _bounded_text(
                self.title,
                field_name="commitment_title",
                limit=MAX_TITLE_CHARACTERS,
                required=True,
            ),
        )
        object.__setattr__(
            self,
            "notes",
            _bounded_text(
                self.notes,
                field_name="commitment_notes",
                limit=MAX_NOTES_CHARACTERS,
            ),
        )
        if self.status not in {"active", "completed", "archived"}:
            raise ValueError("invalid_commitment_status")
        if self.recurrence not in {"none", "daily", "weekly", "monthly"}:
            raise ValueError("invalid_commitment_recurrence")
        for name in (
            "due_at",
            "remind_at",
            "created_at",
            "updated_at",
            "completed_at",
            "last_notified_at",
        ):
            parse_datetime(getattr(self, name), field_name=name, optional=(name not in {"created_at", "updated_at"}))
        _bounded_text(self.source_turn_id, field_name="source_turn_id", limit=160)
        _bounded_text(
            self.workspace_scope_key,
            field_name="workspace_scope_key",
            limit=256,
            required=True,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            field_name: getattr(self, field_name)
            for field_name in self.__dataclass_fields__
        }

    @classmethod
    def from_dict(cls, value: object) -> Commitment:
        if not isinstance(value, dict):
            raise ValueError("invalid_commitment")
        _require_exact_fields(value, cls)
        return cls(**value)

    def notification_time(self) -> datetime | None:
        return parse_datetime(
            self.remind_at or self.due_at,
            field_name="notification_time",
        )


@dataclass(frozen=True, slots=True)
class ContinuityReview:
    review_id: str
    period_start: str
    period_end: str
    content: str
    status: ReviewStatus = "pending"
    source_turn_ids: tuple[str, ...] = ()
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        _bounded_text(self.review_id, field_name="review_id", limit=96, required=True)
        parse_datetime(self.period_start, field_name="period_start", optional=False)
        parse_datetime(self.period_end, field_name="period_end", optional=False)
        object.__setattr__(
            self,
            "content",
            _bounded_text(
                self.content,
                field_name="review_content",
                limit=MAX_REVIEW_CHARACTERS,
                required=True,
            ),
        )
        if self.status not in {"pending", "confirmed", "archived"}:
            raise ValueError("invalid_review_status")
        if len(self.source_turn_ids) > 200:
            raise ValueError("too_many_review_sources")
        for source in self.source_turn_ids:
            _bounded_text(source, field_name="review_source", limit=160, required=True)
        parse_datetime(self.created_at, field_name="created_at", optional=False)
        parse_datetime(self.updated_at, field_name="updated_at", optional=False)

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            field_name: getattr(self, field_name)
            for field_name in self.__dataclass_fields__
        }
        result["source_turn_ids"] = list(self.source_turn_ids)
        return result

    @classmethod
    def from_dict(cls, value: object) -> ContinuityReview:
        if not isinstance(value, dict):
            raise ValueError("invalid_review")
        _require_exact_fields(value, cls)
        return cls(
            **{
                **value,
                "source_turn_ids": tuple(value.get("source_turn_ids") or ()),
            }
        )


@dataclass(frozen=True, slots=True)
class ContinuityDelivery:
    delivery_id: str
    kind: DeliveryKind
    source_id: str
    facts: dict[str, object]
    status: DeliveryStatus = "staged"
    speech: str = ""
    affect: str = "neutral"
    created_at: str = ""
    updated_at: str = ""
    history_turn_id: str = ""
    error: str = ""

    def __post_init__(self) -> None:
        _bounded_text(self.delivery_id, field_name="delivery_id", limit=96, required=True)
        if self.kind not in {"reminder", "check_in", "weekly_review", "welcome_back"}:
            raise ValueError("invalid_delivery_kind")
        _bounded_text(self.source_id, field_name="delivery_source_id", limit=160)
        if self.status not in _DELIVERY_ORDER:
            raise ValueError("invalid_delivery_status")
        if not isinstance(self.facts, dict):
            raise ValueError("invalid_delivery_facts")
        encoded_facts = json.dumps(self.facts, ensure_ascii=False)
        if len(encoded_facts) > 64_000:
            raise ValueError("delivery_facts_too_large")
        _bounded_text(self.speech, field_name="delivery_speech", limit=MAX_REVIEW_CHARACTERS)
        _bounded_text(self.affect, field_name="delivery_affect", limit=40, required=True)
        parse_datetime(self.created_at, field_name="created_at", optional=False)
        parse_datetime(self.updated_at, field_name="updated_at", optional=False)
        _bounded_text(self.history_turn_id, field_name="history_turn_id", limit=160)
        _bounded_text(self.error, field_name="delivery_error", limit=2_000)

    def to_dict(self) -> dict[str, object]:
        return {
            field_name: getattr(self, field_name)
            for field_name in self.__dataclass_fields__
        }

    @classmethod
    def from_dict(cls, value: object) -> ContinuityDelivery:
        if not isinstance(value, dict):
            raise ValueError("invalid_delivery")
        _require_exact_fields(value, cls)
        return cls(**value)


@dataclass(frozen=True, slots=True)
class ContinuityState:
    revision: int = 0
    settings: ContinuitySettings = field(default_factory=ContinuitySettings)
    commitments: tuple[Commitment, ...] = ()
    reviews: tuple[ContinuityReview, ...] = ()
    deliveries: tuple[ContinuityDelivery, ...] = ()
    last_interaction_at: str = ""
    last_proactive_at: str = ""
    proactive_day: str = ""
    proactive_count: int = 0
    last_weekly_review_period: str = ""

    def __post_init__(self) -> None:
        if type(self.revision) is not int or self.revision < 0:
            raise ValueError("invalid_continuity_revision")
        if len(self.commitments) > MAX_COMMITMENTS:
            raise ValueError("too_many_commitments")
        if len(self.reviews) > MAX_REVIEWS:
            raise ValueError("too_many_reviews")
        if len(self.deliveries) > MAX_DELIVERIES:
            raise ValueError("too_many_deliveries")
        _unique_ids((item.commitment_id for item in self.commitments), "commitment")
        _unique_ids((item.review_id for item in self.reviews), "review")
        _unique_ids((item.delivery_id for item in self.deliveries), "delivery")
        parse_datetime(self.last_interaction_at, field_name="last_interaction_at")
        parse_datetime(self.last_proactive_at, field_name="last_proactive_at")
        if self.proactive_day:
            try:
                datetime.strptime(self.proactive_day, "%Y-%m-%d")
            except ValueError as exc:
                raise ValueError("invalid_proactive_day") from exc
        if type(self.proactive_count) is not int or self.proactive_count < 0:
            raise ValueError("invalid_proactive_count")
        _bounded_text(
            self.last_weekly_review_period,
            field_name="last_weekly_review_period",
            limit=32,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": CONTINUITY_SCHEMA_VERSION,
            "revision": self.revision,
            "settings": self.settings.to_dict(),
            "commitments": [item.to_dict() for item in self.commitments],
            "reviews": [item.to_dict() for item in self.reviews],
            "deliveries": [item.to_dict() for item in self.deliveries],
            "last_interaction_at": self.last_interaction_at,
            "last_proactive_at": self.last_proactive_at,
            "proactive_day": self.proactive_day,
            "proactive_count": self.proactive_count,
            "last_weekly_review_period": self.last_weekly_review_period,
        }

    @classmethod
    def from_dict(cls, value: object) -> ContinuityState:
        if not isinstance(value, dict):
            raise ValueError("continuity_root_must_be_object")
        expected = {
            "schema_version",
            "revision",
            "settings",
            "commitments",
            "reviews",
            "deliveries",
            "last_interaction_at",
            "last_proactive_at",
            "proactive_day",
            "proactive_count",
            "last_weekly_review_period",
        }
        if set(value) != expected:
            raise ValueError("invalid_continuity_fields")
        if value.get("schema_version") != CONTINUITY_SCHEMA_VERSION:
            raise ValueError("unsupported_continuity_schema")
        commitments = value.get("commitments")
        reviews = value.get("reviews")
        deliveries = value.get("deliveries")
        if not isinstance(commitments, list) or not isinstance(reviews, list) or not isinstance(deliveries, list):
            raise ValueError("invalid_continuity_collections")
        return cls(
            revision=value["revision"],
            settings=ContinuitySettings.from_dict(value["settings"]),
            commitments=tuple(Commitment.from_dict(item) for item in commitments),
            reviews=tuple(ContinuityReview.from_dict(item) for item in reviews),
            deliveries=tuple(ContinuityDelivery.from_dict(item) for item in deliveries),
            last_interaction_at=str(value.get("last_interaction_at") or ""),
            last_proactive_at=str(value.get("last_proactive_at") or ""),
            proactive_day=str(value.get("proactive_day") or ""),
            proactive_count=value.get("proactive_count"),
            last_weekly_review_period=str(value.get("last_weekly_review_period") or ""),
        )


class ContinuityStore:
    """Markdown truth for commitments, proactive rhythm and review drafts."""

    def __init__(self, memory_root: str | Path) -> None:
        self.path = Path(memory_root) / "continuity.md"
        self._lock = threading.RLock()

    def read(self) -> ContinuityState:
        with self._lock:
            if not self.path.exists():
                state = ContinuityState()
                self._write_exact(state)
                return state
            try:
                source = read_bounded_bytes(
                    self.path,
                    max_bytes=MAX_CONTINUITY_FILE_BYTES,
                ).decode("utf-8")
            except (OSError, UnicodeDecodeError, StorageBoundaryError) as exc:
                raise ValueError("continuity_source_unreadable") from exc
            start = source.find(CONTINUITY_HEADER_PREFIX)
            end = source.find(CONTINUITY_HEADER_SUFFIX, start + len(CONTINUITY_HEADER_PREFIX))
            if start != 0 or end < 0:
                raise ValueError("continuity_header_missing")
            raw = source[len(CONTINUITY_HEADER_PREFIX) : end]
            try:
                payload = strict_json_loads(raw)
            except JsonDocumentError as exc:
                raise ValueError("continuity_header_invalid") from exc
            return ContinuityState.from_dict(payload)

    def save(self, state: ContinuityState, *, expected_revision: int | None = None) -> ContinuityState:
        with self._lock:
            current = self.read()
            if expected_revision is not None and current.revision != expected_revision:
                raise ValueError("continuity_revision_conflict")
            saved = replace(state, revision=current.revision + 1)
            self._write_exact(saved)
            return saved

    def _write_exact(self, state: ContinuityState) -> None:
        source = _render_continuity(state)
        payload = source.encode("utf-8")
        ensure_payload_within_boundary(
            self.path,
            payload,
            max_bytes=MAX_CONTINUITY_FILE_BYTES,
        )
        atomic_write_text(self.path, source)


class ContinuityService:
    def __init__(self, store: ContinuityStore) -> None:
        self.store = store

    def snapshot(self) -> dict[str, object]:
        return self.store.read().to_dict()

    def update_settings(self, **changes: object) -> ContinuitySettings:
        state = self.store.read()
        unknown = set(changes) - set(ContinuitySettings.__dataclass_fields__)
        if unknown:
            raise ValueError("unknown_continuity_setting")
        settings = replace(state.settings, **changes)
        self.store.save(replace(state, settings=settings), expected_revision=state.revision)
        return settings

    def create_commitment(
        self,
        *,
        title: str,
        notes: str = "",
        due_at: str = "",
        remind_at: str = "",
        recurrence: Recurrence = "none",
        source_turn_id: str = "",
        workspace_scope_key: str = "global",
        now: datetime | None = None,
    ) -> Commitment:
        moment = now or utc_now()
        timestamp = iso_utc(moment)
        commitment = Commitment(
            commitment_id=f"commitment_{uuid4().hex[:16]}",
            title=title,
            notes=notes,
            due_at=(iso_utc(parse_datetime(due_at, field_name="due_at", optional=False)) if due_at else ""),
            remind_at=(iso_utc(parse_datetime(remind_at, field_name="remind_at", optional=False)) if remind_at else ""),
            recurrence=recurrence,
            source_turn_id=source_turn_id,
            workspace_scope_key=workspace_scope_key or "global",
            created_at=timestamp,
            updated_at=timestamp,
        )
        state = self.store.read()
        self.store.save(
            replace(state, commitments=(*state.commitments, commitment)),
            expected_revision=state.revision,
        )
        return commitment

    def update_commitment(
        self,
        commitment_id: str,
        *,
        title: str | None = None,
        notes: str | None = None,
        due_at: str | None = None,
        remind_at: str | None = None,
        recurrence: Recurrence | None = None,
        now: datetime | None = None,
    ) -> Commitment:
        state = self.store.read()
        current = _find_commitment(state, commitment_id)
        timestamp = iso_utc(now)
        updated = replace(
            current,
            title=current.title if title is None else title,
            notes=current.notes if notes is None else notes,
            due_at=current.due_at if due_at is None else _normalized_optional_datetime(due_at, "due_at"),
            remind_at=current.remind_at if remind_at is None else _normalized_optional_datetime(remind_at, "remind_at"),
            recurrence=current.recurrence if recurrence is None else recurrence,
            updated_at=timestamp,
        )
        self._replace_commitment(state, updated)
        return updated

    def set_commitment_status(
        self,
        commitment_id: str,
        status: CommitmentStatus,
        *,
        now: datetime | None = None,
    ) -> Commitment:
        state = self.store.read()
        current = _find_commitment(state, commitment_id)
        timestamp = iso_utc(now)
        updated = replace(
            current,
            status=status,
            completed_at=(timestamp if status == "completed" else ""),
            updated_at=timestamp,
        )
        self._replace_commitment(state, updated)
        return updated

    def commitments(self, *, include_archived: bool = False) -> list[dict[str, object]]:
        values = [
            item.to_dict()
            for item in self.store.read().commitments
            if include_archived or item.status != "archived"
        ]
        return sorted(
            values,
            key=lambda item: (
                str(item.get("status") or ""),
                str(item.get("remind_at") or item.get("due_at") or "9999"),
                str(item.get("created_at") or ""),
            ),
        )

    def record_interaction(self, *, now: datetime | None = None) -> None:
        state = self.store.read()
        self.store.save(
            replace(state, last_interaction_at=iso_utc(now)),
            expected_revision=state.revision,
        )

    def collect_due_deliveries(
        self,
        *,
        now: datetime | None = None,
        weekly_facts: dict[str, object] | None = None,
    ) -> tuple[ContinuityDelivery, ...]:
        moment = now or utc_now()
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError("timezone_aware_datetime_required")
        state = self.store.read()
        settings = state.settings
        if not settings.proactive_enabled or settings.is_quiet(moment):
            return ()
        local_day = moment.astimezone().date().isoformat()
        count = state.proactive_count if state.proactive_day == local_day else 0
        available = max(0, settings.max_proactive_per_day - count)
        if not available:
            return ()
        deliveries: list[ContinuityDelivery] = []
        commitments = list(state.commitments)
        for index, item in enumerate(commitments):
            if len(deliveries) >= available or item.status != "active":
                continue
            notify_at = item.notification_time()
            if notify_at is None or notify_at > moment:
                continue
            last_notified = parse_datetime(
                item.last_notified_at,
                field_name="last_notified_at",
            )
            if last_notified is not None and last_notified >= notify_at:
                continue
            delivery = _new_delivery(
                "reminder",
                source_id=item.commitment_id,
                facts={
                    "title": item.title,
                    "notes": item.notes,
                    "due_at": item.due_at,
                    "remind_at": item.remind_at,
                    "recurrence": item.recurrence,
                    "source_turn_id": item.source_turn_id,
                },
                now=moment,
            )
            deliveries.append(delivery)
            next_due = _advance_schedule(item.due_at, item.recurrence, moment)
            next_reminder = _advance_schedule(
                item.remind_at,
                item.recurrence,
                moment,
            )
            commitments[index] = replace(
                item,
                last_notified_at=iso_utc(moment),
                due_at=next_due,
                remind_at=next_reminder,
                updated_at=iso_utc(moment),
            )
        if len(deliveries) < available and settings.weekly_review_enabled:
            period = _weekly_period(moment)
            local = moment.astimezone()
            if (
                local.weekday() == settings.weekly_review_day
                and local.hour >= settings.weekly_review_hour
                and state.last_weekly_review_period != period
            ):
                deliveries.append(
                    _new_delivery(
                        "weekly_review",
                        source_id=period,
                        facts=dict(weekly_facts or {"period": period}),
                        now=moment,
                    )
                )
                state = replace(state, last_weekly_review_period=period)
        if len(deliveries) < available and _check_in_due(state, moment):
            deliveries.append(
                _new_delivery(
                    "check_in",
                    source_id=iso_utc(moment),
                    facts={
                        "last_interaction_at": state.last_interaction_at,
                        "hours_since_interaction": _hours_since(state.last_interaction_at, moment),
                    },
                    now=moment,
                )
            )
        if not deliveries:
            return ()
        next_state = replace(
            state,
            commitments=tuple(commitments),
            deliveries=_bounded_deliveries((*state.deliveries, *deliveries)),
            last_proactive_at=iso_utc(moment),
            proactive_day=local_day,
            proactive_count=count + len(deliveries),
        )
        self.store.save(next_state, expected_revision=state.revision)
        return tuple(deliveries)

    def stage_welcome_back(
        self,
        *,
        now: datetime | None = None,
    ) -> ContinuityDelivery | None:
        moment = now or utc_now()
        state = self.store.read()
        settings = state.settings
        if (
            not settings.proactive_enabled
            or settings.is_quiet(moment)
            or not state.last_interaction_at
        ):
            return None
        hours = _hours_since(state.last_interaction_at, moment)
        if hours < settings.welcome_back_after_hours:
            return None
        local_day = moment.astimezone().date().isoformat()
        count = state.proactive_count if state.proactive_day == local_day else 0
        if count >= settings.max_proactive_per_day:
            return None
        existing = next(
            (
                item
                for item in reversed(state.deliveries)
                if item.kind == "welcome_back"
                and item.created_at > state.last_interaction_at
            ),
            None,
        )
        if existing is not None:
            return None
        delivery = _new_delivery(
            "welcome_back",
            source_id=state.last_interaction_at,
            facts={
                "last_interaction_at": state.last_interaction_at,
                "hours_since_interaction": hours,
            },
            now=moment,
        )
        self.store.save(
            replace(
                state,
                deliveries=_bounded_deliveries((*state.deliveries, delivery)),
                last_proactive_at=iso_utc(moment),
                proactive_day=local_day,
                proactive_count=count + 1,
            ),
            expected_revision=state.revision,
        )
        return delivery

    def pending_deliveries(self) -> tuple[ContinuityDelivery, ...]:
        return tuple(
            item
            for item in self.store.read().deliveries
            if item.status != "presented"
        )

    def enrich_delivery(
        self,
        delivery_id: str,
        *,
        speech: str,
        affect: str,
        now: datetime | None = None,
    ) -> ContinuityDelivery:
        state = self.store.read()
        current = _find_delivery(state, delivery_id)
        if _DELIVERY_ORDER[current.status] >= _DELIVERY_ORDER["enriched"]:
            return current
        updated = replace(
            current,
            status="enriched",
            speech=speech,
            affect=affect,
            updated_at=iso_utc(now),
            error="",
        )
        self._replace_delivery(state, updated)
        return updated

    def advance_delivery(
        self,
        delivery_id: str,
        status: DeliveryStatus,
        *,
        history_turn_id: str = "",
        error: str = "",
        now: datetime | None = None,
    ) -> ContinuityDelivery:
        state = self.store.read()
        current = _find_delivery(state, delivery_id)
        if _DELIVERY_ORDER[status] < _DELIVERY_ORDER[current.status]:
            return current
        updated = replace(
            current,
            status=status,
            history_turn_id=history_turn_id or current.history_turn_id,
            error=error,
            updated_at=iso_utc(now),
        )
        self._replace_delivery(state, updated)
        return updated

    def create_review_from_delivery(
        self,
        delivery_id: str,
        *,
        content: str,
        source_turn_ids: tuple[str, ...],
        now: datetime | None = None,
    ) -> ContinuityReview:
        state = self.store.read()
        delivery = _find_delivery(state, delivery_id)
        if delivery.kind != "weekly_review":
            raise ValueError("delivery_is_not_weekly_review")
        existing = next(
            (item for item in state.reviews if item.review_id == f"review_{delivery.source_id}"),
            None,
        )
        if existing is not None:
            return existing
        moment = now or utc_now()
        start, end = _period_bounds(moment)
        review = ContinuityReview(
            review_id=f"review_{delivery.source_id}",
            period_start=iso_utc(start),
            period_end=iso_utc(end),
            content=content,
            source_turn_ids=source_turn_ids,
            created_at=iso_utc(moment),
            updated_at=iso_utc(moment),
        )
        self.store.save(
            replace(state, reviews=_bounded_reviews((*state.reviews, review))),
            expected_revision=state.revision,
        )
        return review

    def set_review_status(self, review_id: str, status: ReviewStatus) -> ContinuityReview:
        state = self.store.read()
        current = next((item for item in state.reviews if item.review_id == review_id), None)
        if current is None:
            raise ValueError("unknown_review")
        updated = replace(current, status=status, updated_at=iso_utc())
        reviews = tuple(updated if item.review_id == review_id else item for item in state.reviews)
        self.store.save(replace(state, reviews=reviews), expected_revision=state.revision)
        return updated

    def _replace_commitment(self, state: ContinuityState, updated: Commitment) -> None:
        commitments = tuple(
            updated if item.commitment_id == updated.commitment_id else item
            for item in state.commitments
        )
        self.store.save(
            replace(state, commitments=commitments),
            expected_revision=state.revision,
        )

    def _replace_delivery(self, state: ContinuityState, updated: ContinuityDelivery) -> None:
        deliveries = tuple(
            updated if item.delivery_id == updated.delivery_id else item
            for item in state.deliveries
        )
        self.store.save(
            replace(state, deliveries=deliveries),
            expected_revision=state.revision,
        )


def _find_commitment(state: ContinuityState, commitment_id: str) -> Commitment:
    item = next(
        (candidate for candidate in state.commitments if candidate.commitment_id == commitment_id),
        None,
    )
    if item is None:
        raise ValueError("unknown_commitment")
    return item


def _find_delivery(state: ContinuityState, delivery_id: str) -> ContinuityDelivery:
    item = next(
        (candidate for candidate in state.deliveries if candidate.delivery_id == delivery_id),
        None,
    )
    if item is None:
        raise ValueError("unknown_delivery")
    return item


def _new_delivery(
    kind: DeliveryKind,
    *,
    source_id: str,
    facts: dict[str, object],
    now: datetime,
) -> ContinuityDelivery:
    timestamp = iso_utc(now)
    return ContinuityDelivery(
        delivery_id=f"continuity_{uuid4().hex[:16]}",
        kind=kind,
        source_id=source_id,
        facts=facts,
        created_at=timestamp,
        updated_at=timestamp,
    )


def _check_in_due(state: ContinuityState, now: datetime) -> bool:
    last = parse_datetime(state.last_interaction_at, field_name="last_interaction_at")
    if last is None:
        return False
    threshold = timedelta(hours=state.settings.check_in_after_hours)
    if now - last < threshold:
        return False
    proactive = parse_datetime(state.last_proactive_at, field_name="last_proactive_at")
    return proactive is None or now - proactive >= threshold


def _hours_since(value: str, now: datetime) -> int:
    previous = parse_datetime(value, field_name="last_interaction_at")
    if previous is None:
        return 0
    return max(0, int((now - previous).total_seconds() // 3600))


def _weekly_period(value: datetime) -> str:
    local = value.astimezone()
    year, week, _weekday = local.isocalendar()
    return f"{year}-W{week:02d}"


def _period_bounds(value: datetime) -> tuple[datetime, datetime]:
    local = value.astimezone()
    start_local = (local - timedelta(days=local.weekday())).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )
    return (
        start_local.astimezone(timezone.utc),
        (start_local + timedelta(days=7)).astimezone(timezone.utc),
    )


def _next_recurrence(value: datetime, recurrence: Recurrence) -> datetime:
    if recurrence == "daily":
        return value + timedelta(days=1)
    if recurrence == "weekly":
        return value + timedelta(days=7)
    if recurrence == "monthly":
        year = value.year + (1 if value.month == 12 else 0)
        month = 1 if value.month == 12 else value.month + 1
        day = value.day
        while day > 28:
            try:
                return value.replace(year=year, month=month, day=day)
            except ValueError:
                day -= 1
        return value.replace(year=year, month=month, day=day)
    return value


def _advance_schedule(value: str, recurrence: Recurrence, now: datetime) -> str:
    if not value or recurrence == "none":
        return value
    current = parse_datetime(value, field_name="recurrence_time", optional=False)
    assert current is not None
    while current <= now:
        next_value = _next_recurrence(current, recurrence)
        if next_value <= current:
            break
        current = next_value
    return iso_utc(current)


def _normalized_optional_datetime(value: str, field_name: str) -> str:
    if not str(value or "").strip():
        return ""
    return iso_utc(parse_datetime(value, field_name=field_name, optional=False))


def _bounded_deliveries(values: tuple[ContinuityDelivery, ...]) -> tuple[ContinuityDelivery, ...]:
    if len(values) <= MAX_DELIVERIES:
        return values
    presented = [item for item in values if item.status == "presented"]
    active = [item for item in values if item.status != "presented"]
    keep_presented = max(0, MAX_DELIVERIES - len(active))
    return tuple((*presented[-keep_presented:], *active)) if keep_presented else tuple(active)


def _bounded_reviews(values: tuple[ContinuityReview, ...]) -> tuple[ContinuityReview, ...]:
    return values[-MAX_REVIEWS:]


def _unique_ids(values: Any, kind: str) -> None:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            raise ValueError(f"duplicate_{kind}_id")
        seen.add(value)


def _require_exact_fields(value: dict[str, Any], cls: type[Any]) -> None:
    if set(value) != set(cls.__dataclass_fields__):
        raise ValueError(f"invalid_{cls.__name__.lower()}_fields")


def _render_continuity(state: ContinuityState) -> str:
    payload = json.dumps(
        state.to_dict(),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    lines = [
        f"{CONTINUITY_HEADER_PREFIX}{payload}{CONTINUITY_HEADER_SUFFIX}",
        "",
        "# Continuity",
        "",
        "这份文件是提醒、主动陪伴节奏和周期回顾的可读真源。请通过 Lumina 修改，以保留修订与投递状态。",
        "",
        "## Settings",
        "",
        f"- 主动陪伴: {'开启' if state.settings.proactive_enabled else '关闭'}",
        f"- 安静时间: {state.settings.quiet_start}–{state.settings.quiet_end}",
        f"- 每日主动消息上限: {state.settings.max_proactive_per_day}",
        "",
        "## Commitments",
        "",
    ]
    if state.commitments:
        for item in state.commitments:
            marker = "x" if item.status == "completed" else " "
            schedule = item.remind_at or item.due_at or "未设时间"
            lines.append(
                f"- [{marker}] {item.title} · {item.status} · {schedule} · `{item.commitment_id}`"
            )
    else:
        lines.append("- 暂无")
    lines.extend(("", "## Reviews", ""))
    if state.reviews:
        for item in state.reviews:
            lines.extend(
                (
                    f"### {item.review_id} · {item.status}",
                    "",
                    item.content,
                    "",
                )
            )
    else:
        lines.append("- 暂无")
    lines.extend(("", "## Delivery Outbox", ""))
    pending = [item for item in state.deliveries if item.status != "presented"]
    if pending:
        for item in pending:
            lines.append(f"- {item.kind} · {item.status} · `{item.delivery_id}`")
    else:
        lines.append("- 无待投递事项")
    return "\n".join(lines).rstrip() + "\n"
