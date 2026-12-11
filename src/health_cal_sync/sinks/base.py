from __future__ import annotations

from datetime import datetime
from typing import Optional, Protocol

from health_cal_sync.models import CalendarEventSpec, CalendarInfo, RemoteCalendarEvent


class CalendarSink(Protocol):
    name: str

    def list_calendars(self) -> list[CalendarInfo]: ...

    def create_calendar(
        self,
        summary: str,
        time_zone: str,
        description: str = "",
        color_id: Optional[str] = None,
    ) -> CalendarInfo: ...

    def list_events(
        self,
        calendar_id: str,
        time_min: datetime,
        time_max: datetime,
    ) -> list[RemoteCalendarEvent]: ...

    def find_event_by_sync_key(
        self,
        calendar_id: str,
        sync_key: str,
    ) -> Optional[RemoteCalendarEvent]: ...

    def create_event(self, spec: CalendarEventSpec) -> RemoteCalendarEvent: ...

    def update_event(self, event_id: str, spec: CalendarEventSpec) -> RemoteCalendarEvent: ...

    def delete_event(self, calendar_id: str, event_id: str) -> None: ...
