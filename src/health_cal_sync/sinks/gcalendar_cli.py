from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime
from typing import Any, Callable, Optional

from health_cal_sync.models import CalendarEventSpec, CalendarInfo, RemoteCalendarEvent
from health_cal_sync.sinks.google_calendar_api import SYNC_KEY_PATTERN, _parse_calendar_event
from health_cal_sync.sources.base import format_rfc3339_utc

RunnerFn = Callable[[list[str]], tuple[int, str, str]]
EVENT_ID_PATTERN = re.compile(r"ID:\s*([^\s]+)")
LINK_PATTERN = re.compile(r"Link:\s*(https?://\S+)")


def _default_runner(args: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(args, capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout, proc.stderr


class GCalendarCliSink:
    name = "gcalendar_cli"

    def __init__(
        self,
        binary: str = "gcalendar",
        runner: Optional[RunnerFn] = None,
    ) -> None:
        self._binary = binary
        self._runner = runner or _default_runner

    def _run(self, subargs: list[str]) -> str:
        cmd = [self._binary, *subargs]
        code, stdout, stderr = self._runner(cmd)
        if code != 0:
            err = (stderr or stdout).strip()
            raise RuntimeError(f"gcalendar command failed ({code}): {err}")
        return stdout

    def list_calendars(self) -> list[CalendarInfo]:
        raw = self._run(["readonly", "calendars", "--json"])
        items = json.loads(raw) if raw.strip() else []
        calendars: list[CalendarInfo] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            calendars.append(
                CalendarInfo(
                    calendar_id=str(item["id"]),
                    summary=str(item.get("summaryOverride") or item.get("summary") or item["id"]),
                    time_zone=str(item.get("timeZone") or "UTC"),
                    access_role=str(item.get("accessRole") or "reader"),
                    primary=bool(item.get("primary", False)),
                )
            )
        return calendars

    def create_calendar(
        self,
        summary: str,
        time_zone: str,
        description: str = "",
        color_id: Optional[str] = None,
    ) -> CalendarInfo:
        raise NotImplementedError(
            f"The gcalendar CLI backend cannot create new calendar '{summary}'. "
            "Create it once in Google Calendar (calendar.google.com) or switch calendars.backend "
            "to 'google_calendar_api'."
        )

    def list_events(
        self,
        calendar_id: str,
        time_min: datetime,
        time_max: datetime,
    ) -> list[RemoteCalendarEvent]:
        raw = self._run(
            [
                "readonly",
                "events",
                "--cal",
                calendar_id,
                "--start",
                format_rfc3339_utc(time_min),
                "--end",
                format_rfc3339_utc(time_max),
                "--max",
                "250",
                "--json",
            ]
        )
        items = json.loads(raw) if raw.strip() else []
        events: list[RemoteCalendarEvent] = []
        for item in items:
            parsed = _parse_calendar_event(calendar_id, item)
            if parsed is not None:
                events.append(parsed)
        return events

    def find_event_by_sync_key(
        self,
        calendar_id: str,
        sync_key: str,
    ) -> Optional[RemoteCalendarEvent]:
        raw = self._run(
            [
                "readonly",
                "search",
                sync_key,
                "--cal",
                calendar_id,
                "--max",
                "5",
                "--json",
            ]
        )
        items = json.loads(raw) if raw.strip() else []
        for item in items:
            parsed = _parse_calendar_event(calendar_id, item)
            if parsed is not None and parsed.sync_key == sync_key:
                return parsed
        return None

    def create_event(self, spec: CalendarEventSpec) -> RemoteCalendarEvent:
        args = [
            "mutate",
            "create",
            "--cal",
            spec.calendar_id,
            "--summary",
            spec.summary,
            "--description",
            spec.description,
            "--start",
            spec.start.isoformat(),
            "--end",
            spec.end.isoformat(),
            "--transparency",
            spec.transparency,
            "--send-updates",
            "none",
        ]
        if spec.color_id:
            args.extend(["--color", str(spec.color_id)])
        out = self._run(args)
        event_id = _extract_cli_event_id(out, fallback=spec.sync_key)
        link_match = LINK_PATTERN.search(out)
        return RemoteCalendarEvent(
            event_id=event_id,
            calendar_id=spec.calendar_id,
            summary=spec.summary,
            start=spec.start,
            end=spec.end,
            sync_key=spec.sync_key,
            content_hash=spec.content_hash,
            html_link=link_match.group(1) if link_match else None,
        )

    def update_event(self, event_id: str, spec: CalendarEventSpec) -> RemoteCalendarEvent:
        args = [
            "mutate",
            "update",
            event_id,
            "--cal",
            spec.calendar_id,
            "--summary",
            spec.summary,
            "--description",
            spec.description,
            "--start",
            spec.start.isoformat(),
            "--end",
            spec.end.isoformat(),
            "--transparency",
            spec.transparency,
            "--send-updates",
            "none",
        ]
        if spec.color_id:
            args.extend(["--color", str(spec.color_id)])
        self._run(args)
        return RemoteCalendarEvent(
            event_id=event_id,
            calendar_id=spec.calendar_id,
            summary=spec.summary,
            start=spec.start,
            end=spec.end,
            sync_key=spec.sync_key,
            content_hash=spec.content_hash,
        )

    def delete_event(self, calendar_id: str, event_id: str) -> None:
        self._run(
            [
                "mutate",
                "delete",
                event_id,
                "--cal",
                calendar_id,
                "--send-updates",
                "none",
            ]
        )


def _extract_cli_event_id(output: str, fallback: str) -> str:
    stripped = output.strip()
    if stripped.startswith("{"):
        try:
            payload: dict[str, Any] = json.loads(stripped)
            if payload.get("id"):
                return str(payload["id"])
        except Exception:
            pass
    match = EVENT_ID_PATTERN.search(output)
    if match:
        return match.group(1)
    sync_match = SYNC_KEY_PATTERN.search(output)
    if sync_match:
        return sync_match.group(1)
    return fallback
