from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional, Union


class RecordKind(str, Enum):
    ACTIVITY = "activity"
    SLEEP = "sleep"


class SleepStageType(str, Enum):
    UNKNOWN = "unknown"
    AWAKE = "awake"
    ASLEEP = "asleep"
    OUT_OF_BED = "out_of_bed"
    LIGHT = "light"
    DEEP = "deep"
    REM = "rem"
    AWAKE_IN_BED = "awake_in_bed"
    RESTLESS = "restless"


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def stable_hash(*parts: str, length: int = 24) -> str:
    payload = "|".join(parts).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:length]


@dataclass(frozen=True)
class SleepStage:
    stage: SleepStageType
    start: datetime
    end: datetime

    @property
    def duration_seconds(self) -> float:
        return max(0.0, (ensure_utc(self.end) - ensure_utc(self.start)).total_seconds())


@dataclass
class ActivityRecord:
    source: str
    external_id: str
    activity_type: str
    display_name: str
    start: datetime
    end: datetime
    active_duration_seconds: Optional[float] = None
    distance_meters: Optional[float] = None
    calories_kcal: Optional[float] = None
    steps: Optional[int] = None
    average_heart_rate: Optional[float] = None
    elevation_gain_meters: Optional[float] = None
    notes: Optional[str] = None
    origin_app: Optional[str] = None
    recording_method: Optional[str] = None

    @property
    def kind(self) -> RecordKind:
        return RecordKind.ACTIVITY

    @property
    def duration_seconds(self) -> float:
        return max(0.0, (ensure_utc(self.end) - ensure_utc(self.start)).total_seconds())

    @property
    def effective_duration_seconds(self) -> float:
        if self.active_duration_seconds is not None and self.active_duration_seconds > 0:
            return self.active_duration_seconds
        return self.duration_seconds

    @property
    def sync_key(self) -> str:
        if self.external_id:
            return f"act_{stable_hash(self.source, self.external_id)}"
        start_iso = ensure_utc(self.start).strftime("%Y%m%dT%H%M%SZ")
        end_iso = ensure_utc(self.end).strftime("%Y%m%dT%H%M%SZ")
        return f"act_{stable_hash(self.source, self.activity_type, start_iso, end_iso)}"


@dataclass
class SleepRecord:
    source: str
    external_id: str
    start: datetime
    end: datetime
    is_main_sleep: Optional[bool] = None
    sleep_type: Optional[str] = None
    minutes_asleep: Optional[float] = None
    minutes_awake: Optional[float] = None
    minutes_to_fall_asleep: Optional[float] = None
    minutes_after_wakeup: Optional[float] = None
    efficiency_percent: Optional[float] = None
    stage_minutes: dict[str, float] = field(default_factory=dict)
    stages: list[SleepStage] = field(default_factory=list)
    origin_app: Optional[str] = None
    notes: Optional[str] = None

    @property
    def kind(self) -> RecordKind:
        return RecordKind.SLEEP

    @property
    def duration_seconds(self) -> float:
        return max(0.0, (ensure_utc(self.end) - ensure_utc(self.start)).total_seconds())

    @property
    def is_nap(self) -> bool:
        if self.is_main_sleep is False:
            return True
        if self.is_main_sleep is True:
            return False
        return self.duration_seconds < 3 * 3600

    @property
    def sync_key(self) -> str:
        if self.external_id:
            return f"slp_{stable_hash(self.source, self.external_id)}"
        start_iso = ensure_utc(self.start).strftime("%Y%m%dT%H%M%SZ")
        end_iso = ensure_utc(self.end).strftime("%Y%m%dT%H%M%SZ")
        return f"slp_{stable_hash(self.source, start_iso, end_iso)}"

    def computed_stage_minutes(self) -> dict[str, float]:
        if self.stage_minutes:
            return {k: v for k, v in self.stage_minutes.items() if v > 0}
        totals: dict[str, float] = {}
        for stage in self.stages:
            key = stage.stage.value
            totals[key] = totals.get(key, 0.0) + stage.duration_seconds / 60.0
        return {k: round(v, 1) for k, v in totals.items() if v > 0}

    def computed_minutes_asleep(self) -> Optional[float]:
        if self.minutes_asleep is not None:
            return self.minutes_asleep
        stages = self.computed_stage_minutes()
        asleep_keys = ("light", "deep", "rem", "asleep")
        asleep_total = sum(stages.get(k, 0.0) for k in asleep_keys)
        if asleep_total > 0:
            return round(asleep_total, 1)
        return None

    def computed_minutes_awake(self) -> Optional[float]:
        if self.minutes_awake is not None:
            return self.minutes_awake
        stages = self.computed_stage_minutes()
        awake_keys = ("awake", "awake_in_bed", "out_of_bed", "restless")
        awake_total = sum(stages.get(k, 0.0) for k in awake_keys)
        if awake_total > 0:
            return round(awake_total, 1)
        return None


HealthRecord = Union[ActivityRecord, SleepRecord]


@dataclass(frozen=True)
class CalendarInfo:
    calendar_id: str
    summary: str
    time_zone: str = "UTC"
    access_role: str = "owner"
    primary: bool = False


@dataclass(frozen=True)
class CalendarEventSpec:
    sync_key: str
    content_hash: str
    source: str
    kind: RecordKind
    calendar_id: str
    calendar_name: str
    summary: str
    description: str
    start: datetime
    end: datetime
    transparency: str = "transparent"
    color_id: Optional[str] = None
    disable_reminders: bool = True


@dataclass(frozen=True)
class RemoteCalendarEvent:
    event_id: str
    calendar_id: str
    summary: str
    start: datetime
    end: datetime
    sync_key: Optional[str] = None
    content_hash: Optional[str] = None
    html_link: Optional[str] = None


class SyncActionType(str, Enum):
    CREATED = "created"
    UPDATED = "updated"
    SKIPPED_UNCHANGED = "skipped_unchanged"
    SKIPPED_OVERLAP = "skipped_overlap"
    SKIPPED_FILTERED = "skipped_filtered"
    WOULD_CREATE = "would_create"
    WOULD_UPDATE = "would_update"
    ERROR = "error"


@dataclass(frozen=True)
class SyncActionItem:
    action: SyncActionType
    sync_key: str
    kind: RecordKind
    summary: str
    calendar_name: str
    start: str
    end: str
    event_id: Optional[str] = None
    detail: Optional[str] = None


@dataclass
class SyncStats:
    fetched_activities: int = 0
    fetched_sleep: int = 0
    deduplicated: int = 0
    filtered_out: int = 0
    created: int = 0
    updated: int = 0
    skipped_unchanged: int = 0
    skipped_overlap: int = 0
    would_create: int = 0
    would_update: int = 0
    errors: int = 0
    items: list[SyncActionItem] = field(default_factory=list)

    def record_action(self, item: SyncActionItem) -> None:
        self.items.append(item)
        if item.action == SyncActionType.CREATED:
            self.created += 1
        elif item.action == SyncActionType.UPDATED:
            self.updated += 1
        elif item.action == SyncActionType.SKIPPED_UNCHANGED:
            self.skipped_unchanged += 1
        elif item.action == SyncActionType.SKIPPED_OVERLAP:
            self.skipped_overlap += 1
        elif item.action == SyncActionType.SKIPPED_FILTERED:
            self.filtered_out += 1
        elif item.action == SyncActionType.WOULD_CREATE:
            self.would_create += 1
        elif item.action == SyncActionType.WOULD_UPDATE:
            self.would_update += 1
        elif item.action == SyncActionType.ERROR:
            self.errors += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "fetched_activities": self.fetched_activities,
            "fetched_sleep": self.fetched_sleep,
            "deduplicated": self.deduplicated,
            "filtered_out": self.filtered_out,
            "created": self.created,
            "updated": self.updated,
            "skipped_unchanged": self.skipped_unchanged,
            "skipped_overlap": self.skipped_overlap,
            "would_create": self.would_create,
            "would_update": self.would_update,
            "errors": self.errors,
            "items": [
                {
                    "action": item.action.value,
                    "sync_key": item.sync_key,
                    "kind": item.kind.value,
                    "summary": item.summary,
                    "calendar": item.calendar_name,
                    "start": item.start,
                    "end": item.end,
                    "event_id": item.event_id,
                    "detail": item.detail,
                }
                for item in self.items
            ],
        }
