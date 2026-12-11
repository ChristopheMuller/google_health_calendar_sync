from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from typing import Optional

from health_cal_sync.config import CalendarsConfig, SyncConfig
from health_cal_sync.enums import (
    AOSP_EXERCISE_SESSION_TYPE_MAP,
    AOSP_SLEEP_STAGE_TYPE_MAP,
    normalize_activity_type,
    normalize_google_fit_activity,
    normalize_sleep_stage,
)
from health_cal_sync.formatter import EventFormatter, render_hypnogram
from health_cal_sync.models import (
    ActivityRecord,
    CalendarInfo,
    SleepRecord,
    SleepStage,
    SleepStageType,
)
from health_cal_sync.router import CalendarRouter


class FakeCalendarLookup:
    def __init__(self, calendars: list[CalendarInfo]) -> None:
        self.calendars = list(calendars)
        self.created: list[CalendarInfo] = []

    def list_calendars(self) -> list[CalendarInfo]:
        return list(self.calendars)

    def create_calendar(
        self,
        summary: str,
        time_zone: str,
        description: str = "",
        color_id: Optional[str] = None,
    ) -> CalendarInfo:
        cal = CalendarInfo(
            calendar_id=f"created_{summary.lower()}@group.calendar.google.com",
            summary=summary,
            time_zone=time_zone,
            access_role="owner",
            primary=False,
        )
        self.calendars.append(cal)
        self.created.append(cal)
        return cal


class TestModelsEnumsFormatterRouter(unittest.TestCase):
    def test_aosp_enum_mappings(self) -> None:
        self.assertEqual(AOSP_EXERCISE_SESSION_TYPE_MAP[4], "biking")
        self.assertEqual(AOSP_EXERCISE_SESSION_TYPE_MAP[21], "hiking")
        self.assertEqual(AOSP_EXERCISE_SESSION_TYPE_MAP[33], "running")
        self.assertEqual(AOSP_EXERCISE_SESSION_TYPE_MAP[49], "swimming_pool")
        self.assertEqual(AOSP_EXERCISE_SESSION_TYPE_MAP[53], "walking")
        self.assertEqual(AOSP_EXERCISE_SESSION_TYPE_MAP[57], "yoga")
        self.assertEqual(AOSP_SLEEP_STAGE_TYPE_MAP[4], SleepStageType.LIGHT)
        self.assertEqual(AOSP_SLEEP_STAGE_TYPE_MAP[5], SleepStageType.DEEP)
        self.assertEqual(AOSP_SLEEP_STAGE_TYPE_MAP[6], SleepStageType.REM)

    def test_activity_and_stage_normalization(self) -> None:
        self.assertEqual(normalize_activity_type("EXERCISE_SESSION_TYPE_RUNNING"), "running")
        self.assertEqual(normalize_activity_type("Outdoor Bike"), "biking")
        self.assertEqual(normalize_activity_type(33), "running")
        self.assertEqual(normalize_google_fit_activity(72), "sleep")
        self.assertEqual(normalize_google_fit_activity(8), "running")
        self.assertEqual(normalize_sleep_stage("SLEEP_STAGE_DEEP"), SleepStageType.DEEP)
        self.assertEqual(normalize_sleep_stage(6), SleepStageType.REM)

    def test_activity_formatting_run_and_bike(self) -> None:
        formatter = EventFormatter(SyncConfig(include_emoji=True))
        cal = CalendarInfo(calendar_id="cal_run", summary="Running")
        start = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)
        run = ActivityRecord(
            source="google_health_api",
            external_id="ex_1",
            activity_type="running",
            display_name="Run",
            start=start,
            end=start + timedelta(minutes=42),
            distance_meters=8400.0,
            calories_kcal=520.0,
            steps=6900,
            average_heart_rate=156.0,
            elevation_gain_meters=85.0,
            origin_app="Pixel Watch",
        )
        spec = formatter.build_spec(run, cal)
        self.assertIn("🏃 Run · 8.40 km · 42m", spec.summary)
        self.assertIn("Avg Pace: 5:00 /km", spec.description)
        self.assertIn("Calories: 520 kcal", spec.description)
        self.assertIn("Avg Heart Rate: 156 bpm", spec.description)
        self.assertIn(f"Sync Key: {run.sync_key}", spec.description)

        bike = ActivityRecord(
            source="google_health_api",
            external_id="ex_2",
            activity_type="biking",
            display_name="Bike",
            start=start,
            end=start + timedelta(hours=1),
            distance_meters=24500.0,
        )
        bike_spec = formatter.build_spec(bike, cal)
        self.assertIn("🚴 Bike · 24.50 km · 1h", bike_spec.summary)
        self.assertIn("Avg Speed: 24.5 km/h", bike_spec.description)

    def test_sleep_formatting_with_stages_and_hypnogram(self) -> None:
        formatter = EventFormatter(SyncConfig(include_emoji=True, include_hypnogram=True))
        cal = CalendarInfo(calendar_id="cal_sleep", summary="Sleep")
        base = datetime(2026, 12, 9, 23, 0, tzinfo=timezone.utc)
        stages = [
            SleepStage(SleepStageType.LIGHT, base, base + timedelta(hours=2)),
            SleepStage(SleepStageType.DEEP, base + timedelta(hours=2), base + timedelta(hours=4)),
            SleepStage(SleepStageType.REM, base + timedelta(hours=4), base + timedelta(hours=6)),
            SleepStage(SleepStageType.AWAKE, base + timedelta(hours=6), base + timedelta(hours=6, minutes=30)),
            SleepStage(SleepStageType.LIGHT, base + timedelta(hours=6, minutes=30), base + timedelta(hours=8)),
        ]
        sleep = SleepRecord(
            source="health_connect_db",
            external_id="slp_1",
            start=base,
            end=base + timedelta(hours=8),
            is_main_sleep=True,
            stages=stages,
        )
        spec = formatter.build_spec(sleep, cal)
        self.assertEqual(spec.summary, "😴 Sleep · 7h 30m")
        self.assertIn("Time in Bed: 8h", spec.description)
        self.assertIn("Time Asleep: 7h 30m", spec.description)
        self.assertIn("Efficiency: 94%", spec.description)
        self.assertIn("Deep: 2h", spec.description)
        self.assertIn("Hypnogram", spec.description)
        hypno = render_hypnogram(stages, width=16)
        self.assertIsNotNone(hypno)
        self.assertEqual(len(hypno or ""), 16)

        nap = SleepRecord(
            source="health_connect_db",
            external_id="slp_nap",
            start=base + timedelta(hours=14),
            end=base + timedelta(hours=14, minutes=45),
        )
        nap_spec = formatter.build_spec(nap, cal)
        self.assertEqual(nap_spec.summary, "💤 Nap · 45m")

    def test_calendar_router_overrides_and_auto_create(self) -> None:
        lookup = FakeCalendarLookup(
            [
                CalendarInfo("primary@gmail.com", "Primary", primary=True),
                CalendarInfo("run_id@group.calendar.google.com", "Running"),
            ]
        )
        cfg = CalendarsConfig(
            activities="Activities",
            sleep="Sleep",
            activity_overrides={"running": "Running"},
            auto_create_missing=True,
        )
        router = CalendarRouter(cfg, "Europe/London", lookup)
        now = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)

        treadmill = ActivityRecord("src", "1", "running_treadmill", "Treadmill Run", now, now + timedelta(minutes=30))
        walk = ActivityRecord("src", "2", "walking", "Walk", now, now + timedelta(minutes=25))
        sleep = SleepRecord("src", "3", now, now + timedelta(hours=7))

        self.assertEqual(router.resolve_for_record(treadmill).calendar_id, "run_id@group.calendar.google.com")
        self.assertEqual(router.resolve_for_record(walk).summary, "Activities")
        self.assertEqual(router.resolve_for_record(sleep).summary, "Sleep")
        self.assertEqual(len(lookup.created), 2)


if __name__ == "__main__":
    unittest.main()
