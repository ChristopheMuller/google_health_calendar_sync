from __future__ import annotations

import re
import urllib.parse
from datetime import datetime
from typing import Any, Optional

from health_cal_sync.auth import TokenProvider
from health_cal_sync.http_client import HttpClient
from health_cal_sync.models import CalendarEventSpec, CalendarInfo, RemoteCalendarEvent
from health_cal_sync.sources.base import format_rfc3339_utc, parse_rfc3339

CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"
SYNC_KEY_PATTERN = re.compile(r"Sync Key:\s*([A-Za-z0-9_:-]+)")


class GoogleCalendarApiSink:
    name = "google_calendar_api"

    def __init__(
        self,
        token_provider: TokenProvider,
        http_client: Optional[HttpClient] = None,
        base_url: str = CALENDAR_API_BASE,
    ) -> None:
        self._tokens = token_provider
        self._http = http_client or HttpClient()
        self._base_url = base_url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._tokens.get_access_token()}"}

    def list_calendars(self) -> list[CalendarInfo]:
        calendars: list[CalendarInfo] = []
        page_token: Optional[str] = None
        while True:
            params: dict[str, Any] = {"maxResults": 250}
            if page_token:
                params["pageToken"] = page_token
            payload = self._http.request_json(
                "GET",
                f"{self._base_url}/users/me/calendarList",
                headers=self._headers(),
                params=params,
            )
            for item in payload.get("items") or []:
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
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return calendars

    def create_calendar(
        self,
        summary: str,
        time_zone: str,
        description: str = "",
        color_id: Optional[str] = None,
    ) -> CalendarInfo:
        created = self._http.request_json(
            "POST",
            f"{self._base_url}/calendars",
            headers=self._headers(),
            json_body={
                "summary": summary,
                "timeZone": time_zone,
                "description": description,
            },
        )
        cal_id = str(created["id"])
        if color_id:
            encoded_id = urllib.parse.quote(cal_id, safe="")
            self._http.request_json(
                "PATCH",
                f"{self._base_url}/users/me/calendarList/{encoded_id}",
                headers=self._headers(),
                json_body={"colorId": str(color_id)},
            )
        return CalendarInfo(
            calendar_id=cal_id,
            summary=str(created.get("summary") or summary),
            time_zone=str(created.get("timeZone") or time_zone),
            access_role="owner",
            primary=False,
        )

    def list_events(
        self,
        calendar_id: str,
        time_min: datetime,
        time_max: datetime,
    ) -> list[RemoteCalendarEvent]:
        encoded_id = urllib.parse.quote(calendar_id, safe="")
        events: list[RemoteCalendarEvent] = []
        page_token: Optional[str] = None
        while True:
            params: dict[str, Any] = {
                "timeMin": format_rfc3339_utc(time_min),
                "timeMax": format_rfc3339_utc(time_max),
                "singleEvents": "true",
                "orderBy": "startTime",
                "maxResults": 250,
            }
            if page_token:
                params["pageToken"] = page_token
            payload = self._http.request_json(
                "GET",
                f"{self._base_url}/calendars/{encoded_id}/events",
                headers=self._headers(),
                params=params,
            )
            for item in payload.get("items") or []:
                parsed = _parse_calendar_event(calendar_id, item)
                if parsed is not None:
                    events.append(parsed)
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return events

    def find_event_by_sync_key(
        self,
        calendar_id: str,
        sync_key: str,
    ) -> Optional[RemoteCalendarEvent]:
        encoded_id = urllib.parse.quote(calendar_id, safe="")
        payload = self._http.request_json(
            "GET",
            f"{self._base_url}/calendars/{encoded_id}/events",
            headers=self._headers(),
            params={
                "privateExtendedProperty": f"healthSyncKey={sync_key}",
                "maxResults": 5,
            },
        )
        for item in payload.get("items") or []:
            if isinstance(item, dict) and item.get("status") != "cancelled":
                parsed = _parse_calendar_event(calendar_id, item)
                if parsed is not None:
                    return parsed
        return None

    def create_event(self, spec: CalendarEventSpec) -> RemoteCalendarEvent:
        encoded_id = urllib.parse.quote(spec.calendar_id, safe="")
        payload = self._http.request_json(
            "POST",
            f"{self._base_url}/calendars/{encoded_id}/events",
            headers=self._headers(),
            params={"sendUpdates": "none"},
            json_body=_build_event_body(spec),
        )
        parsed = _parse_calendar_event(spec.calendar_id, payload)
        if parsed is None:
            raise RuntimeError(f"Unexpected Google Calendar create response: {payload}")
        return parsed

    def update_event(self, event_id: str, spec: CalendarEventSpec) -> RemoteCalendarEvent:
        encoded_cal = urllib.parse.quote(spec.calendar_id, safe="")
        encoded_ev = urllib.parse.quote(event_id, safe="")
        payload = self._http.request_json(
            "PATCH",
            f"{self._base_url}/calendars/{encoded_cal}/events/{encoded_ev}",
            headers=self._headers(),
            params={"sendUpdates": "none"},
            json_body=_build_event_body(spec),
        )
        parsed = _parse_calendar_event(spec.calendar_id, payload)
        if parsed is None:
            raise RuntimeError(f"Unexpected Google Calendar update response: {payload}")
        return parsed

    def delete_event(self, calendar_id: str, event_id: str) -> None:
        encoded_cal = urllib.parse.quote(calendar_id, safe="")
        encoded_ev = urllib.parse.quote(event_id, safe="")
        self._http.request(
            "DELETE",
            f"{self._base_url}/calendars/{encoded_cal}/events/{encoded_ev}",
            headers=self._headers(),
            params={"sendUpdates": "none"},
        )


def _build_event_body(spec: CalendarEventSpec) -> dict[str, Any]:
    body: dict[str, Any] = {
        "summary": spec.summary,
        "description": spec.description,
        "start": {"dateTime": spec.start.isoformat()},
        "end": {"dateTime": spec.end.isoformat()},
        "transparency": spec.transparency,
        "extendedProperties": {
            "private": {
                "healthSyncKey": spec.sync_key,
                "healthSyncHash": spec.content_hash,
                "healthSyncSource": spec.source,
                "healthSyncKind": spec.kind.value,
            }
        },
    }
    if spec.color_id:
        body["colorId"] = str(spec.color_id)
    if spec.disable_reminders:
        body["reminders"] = {"useDefault": False, "overrides": []}
    return body


def _parse_calendar_event(calendar_id: str, item: Any) -> Optional[RemoteCalendarEvent]:
    if not isinstance(item, dict):
        return None
    if item.get("status") == "cancelled":
        return None
    start_obj = item.get("start") or {}
    end_obj = item.get("end") or {}
    start_raw = start_obj.get("dateTime")
    end_raw = end_obj.get("dateTime")
    if not start_raw or not end_raw:
        return None

    ext_private = (item.get("extendedProperties") or {}).get("private") or {}
    sync_key = ext_private.get("healthSyncKey")
    content_hash = ext_private.get("healthSyncHash")
    if not sync_key:
        desc = str(item.get("description") or "")
        match = SYNC_KEY_PATTERN.search(desc)
        if match:
            sync_key = match.group(1)

    return RemoteCalendarEvent(
        event_id=str(item["id"]),
        calendar_id=calendar_id,
        summary=str(item.get("summary") or ""),
        start=parse_rfc3339(start_raw),
        end=parse_rfc3339(end_raw),
        sync_key=str(sync_key) if sync_key else None,
        content_hash=str(content_hash) if content_hash else None,
        html_link=item.get("htmlLink"),
    )
