from __future__ import annotations

from typing import Optional, Protocol

from health_cal_sync.config import CalendarsConfig
from health_cal_sync.models import ActivityRecord, CalendarInfo, HealthRecord, SleepRecord


class CalendarLookup(Protocol):
    def list_calendars(self) -> list[CalendarInfo]: ...

    def create_calendar(
        self,
        summary: str,
        time_zone: str,
        description: str = "",
        color_id: Optional[str] = None,
    ) -> CalendarInfo: ...


class CalendarRouter:
    def __init__(
        self,
        config: CalendarsConfig,
        default_timezone: str,
        sink: CalendarLookup,
    ) -> None:
        self._cfg = config
        self._timezone = default_timezone
        self._sink = sink
        self._calendars: Optional[list[CalendarInfo]] = None
        self._cache: dict[str, CalendarInfo] = {}

    def target_identifier(self, record: HealthRecord) -> str:
        if isinstance(record, SleepRecord):
            return self._cfg.sleep
        if isinstance(record, ActivityRecord):
            slug = record.activity_type.lower()
            if slug in self._cfg.activity_overrides:
                return self._cfg.activity_overrides[slug]
            prefix = slug.split("_")[0]
            if prefix in self._cfg.activity_overrides:
                return self._cfg.activity_overrides[prefix]
            return self._cfg.activities
        return self._cfg.activities

    def required_targets(self) -> list[tuple[str, str]]:
        targets: list[tuple[str, str]] = [
            (self._cfg.activities, "activity"),
            (self._cfg.sleep, "sleep"),
        ]
        seen = {self._cfg.activities, self._cfg.sleep}
        for target in self._cfg.activity_overrides.values():
            if target not in seen:
                targets.append((target, "activity"))
                seen.add(target)
        return targets

    def resolve_for_record(self, record: HealthRecord, allow_create: Optional[bool] = None) -> CalendarInfo:
        target = self.target_identifier(record)
        kind = "sleep" if isinstance(record, SleepRecord) else "activity"
        should_create = self._cfg.auto_create_missing if allow_create is None else allow_create
        return self.resolve_target(target, kind=kind, allow_create=should_create)

    def ensure_configured_calendars(self) -> dict[str, CalendarInfo]:
        resolved: dict[str, CalendarInfo] = {}
        for target, kind in self.required_targets():
            resolved[target] = self.resolve_target(target, kind=kind, allow_create=True)
        return resolved

    def resolve_target(self, target: str, kind: str = "activity", allow_create: bool = False) -> CalendarInfo:
        if target in self._cache:
            return self._cache[target]

        calendars = self._load_calendars()
        matched = self._match_calendar(target, calendars)
        if matched is not None:
            self._cache[target] = matched
            return matched

        if not allow_create:
            available = ", ".join(f"{c.summary} ({c.calendar_id})" for c in calendars)
            raise LookupError(
                f"Calendar '{target}' was not found and auto_create_missing is disabled. "
                f"Available calendars: {available}"
            )

        if "@" in target:
            raise LookupError(
                f"Calendar ID '{target}' was not found in your Google Calendar list and cannot "
                "be auto-created by ID. Use a calendar name or check the ID."
            )

        color_id = (
            self._cfg.sleep_calendar_color
            if kind == "sleep"
            else self._cfg.activity_calendar_color
        )
        description = (
            "Synced sleep sessions from health-cal-sync"
            if kind == "sleep"
            else "Synced physical activities from health-cal-sync"
        )
        created = self._sink.create_calendar(
            summary=target,
            time_zone=self._timezone,
            description=description,
            color_id=color_id,
        )
        calendars.append(created)
        self._cache[target] = created
        return created

    def _load_calendars(self) -> list[CalendarInfo]:
        if self._calendars is None:
            self._calendars = list(self._sink.list_calendars())
        return self._calendars

    @staticmethod
    def _match_calendar(target: str, calendars: list[CalendarInfo]) -> Optional[CalendarInfo]:
        if target == "primary":
            for cal in calendars:
                if cal.primary:
                    return cal
        for cal in calendars:
            if cal.calendar_id == target:
                return cal
        for cal in calendars:
            if cal.summary == target and cal.access_role in {"owner", "writer"}:
                return cal
        lowered = target.strip().lower()
        for cal in calendars:
            if cal.summary.strip().lower() == lowered and cal.access_role in {"owner", "writer"}:
                return cal
        for cal in calendars:
            if cal.summary.strip().lower() == lowered:
                return cal
        return None
