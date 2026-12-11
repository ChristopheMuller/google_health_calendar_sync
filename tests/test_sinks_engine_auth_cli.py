from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from health_cal_sync.auth import (
    AuthError,
    ClientCredentials,
    GoogleOAuthManager,
    StaticTokenProvider,
    generate_pkce_pair,
)
from health_cal_sync.cli import main as cli_main
from health_cal_sync.config import AppConfig, CalendarsConfig, SyncConfig, load_config
from health_cal_sync.engine import SyncEngine, deduplicate_records
from health_cal_sync.http_client import ApiError, HttpClient, HttpResponse
from health_cal_sync.models import (
    ActivityRecord,
    CalendarEventSpec,
    CalendarInfo,
    HealthRecord,
    RemoteCalendarEvent,
    SleepRecord,
    SleepStage,
    SleepStageType,
)
from health_cal_sync.sinks.gcalendar_cli import GCalendarCliSink
from health_cal_sync.sinks.google_calendar_api import GoogleCalendarApiSink
from health_cal_sync.state import StateStore
from tests.test_health_connect_and_drive import create_sample_health_connect_zip


class InMemoryCalendarSink:
    name = "memory_calendar"

    def __init__(self, calendars: Optional[list[CalendarInfo]] = None) -> None:
        self.calendars = list(calendars or [])
        self.events: dict[str, dict[str, RemoteCalendarEvent]] = {}
        self._counter = 0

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
            calendar_id=f"cal_{summary.lower()}",
            summary=summary,
            time_zone=time_zone,
            access_role="owner",
        )
        self.calendars.append(cal)
        return cal

    def list_events(
        self,
        calendar_id: str,
        time_min: datetime,
        time_max: datetime,
    ) -> list[RemoteCalendarEvent]:
        return [
            ev
            for ev in self.events.get(calendar_id, {}).values()
            if ev.end >= time_min and ev.start <= time_max
        ]

    def find_event_by_sync_key(
        self,
        calendar_id: str,
        sync_key: str,
    ) -> Optional[RemoteCalendarEvent]:
        for ev in self.events.get(calendar_id, {}).values():
            if ev.sync_key == sync_key:
                return ev
        return None

    def create_event(self, spec: CalendarEventSpec) -> RemoteCalendarEvent:
        self._counter += 1
        ev = RemoteCalendarEvent(
            event_id=f"ev_{self._counter}",
            calendar_id=spec.calendar_id,
            summary=spec.summary,
            start=spec.start,
            end=spec.end,
            sync_key=spec.sync_key,
            content_hash=spec.content_hash,
        )
        self.events.setdefault(spec.calendar_id, {})[ev.event_id] = ev
        return ev

    def update_event(self, event_id: str, spec: CalendarEventSpec) -> RemoteCalendarEvent:
        bucket = self.events.setdefault(spec.calendar_id, {})
        if event_id not in bucket:
            raise ApiError(404, "Event not found")
        ev = RemoteCalendarEvent(
            event_id=event_id,
            calendar_id=spec.calendar_id,
            summary=spec.summary,
            start=spec.start,
            end=spec.end,
            sync_key=spec.sync_key,
            content_hash=spec.content_hash,
        )
        bucket[event_id] = ev
        return ev

    def delete_event(self, calendar_id: str, event_id: str) -> None:
        self.events.get(calendar_id, {}).pop(event_id, None)


class TestEngineSinksAuthCli(unittest.TestCase):
    def test_engine_idempotency_stateless_updates_and_overlaps(self) -> None:
        sink = InMemoryCalendarSink(
            [
                CalendarInfo("cal_run", "Running"),
                CalendarInfo("cal_act", "Activities"),
                CalendarInfo("cal_slp", "Sleep"),
            ]
        )
        start = datetime(2026, 12, 10, 7, 0, tzinfo=timezone.utc)
        sink.events["cal_slp"] = {
            "legacy_1": RemoteCalendarEvent(
                event_id="legacy_1",
                calendar_id="cal_slp",
                summary="Sleep (legacy)",
                start=datetime(2026, 12, 8, 23, 0, tzinfo=timezone.utc),
                end=datetime(2026, 12, 9, 7, 0, tzinfo=timezone.utc),
                sync_key=None,
            )
        }

        cfg = AppConfig(
            calendars=CalendarsConfig(
                activities="Activities",
                sleep="Sleep",
                activity_overrides={"running": "Running"},
            ),
            sync=SyncConfig(
                min_activity_minutes=5.0,
                min_sleep_minutes=20.0,
                skip_existing_overlaps=True,
                state_db_path=":memory:",
            ),
        )

        records: list[HealthRecord] = [
            ActivityRecord("gha", "r1", "running", "Run", start, start + timedelta(minutes=40), distance_meters=8000.0),
            ActivityRecord("gha", "w1", "walking", "Walk", start + timedelta(hours=4), start + timedelta(hours=4, minutes=20)),
            ActivityRecord("gha", "tiny", "walking", "Short Walk", start + timedelta(hours=5), start + timedelta(hours=5, minutes=2)),
            SleepRecord(
                "gha",
                "s_new",
                datetime(2026, 12, 9, 23, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 10, 6, 30, tzinfo=timezone.utc),
                is_main_sleep=True,
            ),
            SleepRecord(
                "gha",
                "s_overlap",
                datetime(2026, 12, 8, 23, 5, tzinfo=timezone.utc),
                datetime(2026, 12, 9, 6, 55, tzinfo=timezone.utc),
                is_main_sleep=True,
            ),
        ]

        with StateStore(":memory:") as state:
            engine = SyncEngine(cfg, sink, state)
            dry_stats = engine.sync_records(records, dry_run=True)
            self.assertEqual(dry_stats.would_create, 3)
            self.assertEqual(dry_stats.filtered_out, 1)
            self.assertEqual(dry_stats.skipped_overlap, 1)
            self.assertEqual(len(sink.events.get("cal_run", {})), 0)

            stats1 = engine.sync_records(records, dry_run=False)
            self.assertEqual(stats1.created, 3)
            self.assertEqual(stats1.filtered_out, 1)
            self.assertEqual(stats1.skipped_overlap, 1)
            self.assertEqual(len(sink.events["cal_run"]), 1)
            self.assertEqual(len(sink.events["cal_act"]), 1)
            self.assertEqual(len(sink.events["cal_slp"]), 2)

            stats2 = engine.sync_records(records, dry_run=False)
            self.assertEqual(stats2.created, 0)
            self.assertEqual(stats2.updated, 0)
            self.assertEqual(stats2.skipped_unchanged, 3)

        with StateStore(":memory:") as fresh_state:
            stateless_engine = SyncEngine(cfg, sink, fresh_state)
            stats3 = stateless_engine.sync_records(records, dry_run=False)
            self.assertEqual(stats3.created, 0)
            self.assertEqual(stats3.updated, 0)
            self.assertEqual(stats3.skipped_unchanged, 3)

            updated_sleep = SleepRecord(
                "gha",
                "s_new",
                datetime(2026, 12, 9, 23, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 10, 6, 30, tzinfo=timezone.utc),
                is_main_sleep=True,
                stages=[
                    SleepStage(
                        SleepStageType.DEEP,
                        datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc),
                        datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc),
                    )
                ],
            )
            stats4 = stateless_engine.sync_records([updated_sleep], dry_run=False)
            self.assertEqual(stats4.updated, 1)
            self.assertEqual(stats4.created, 0)

    def test_dry_run_with_missing_calendars_succeeds(self) -> None:
        sink = InMemoryCalendarSink([])
        cfg = AppConfig(calendars=CalendarsConfig(activities="Activities", sleep="Sleep", auto_create_missing=True))
        start = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
        rec = ActivityRecord("src", "a1", "biking", "Bike", start, start + timedelta(minutes=30))
        with StateStore(":memory:") as state:
            engine = SyncEngine(cfg, sink, state)
            stats = engine.sync_records([rec], dry_run=True)
            self.assertEqual(stats.would_create, 1)
            self.assertEqual(len(sink.calendars), 0)

    def test_deduplicate_records_keeps_richer_record(self) -> None:
        start = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)
        end = start + timedelta(minutes=35)
        sparse = ActivityRecord("src_a", "a1", "running", "Run", start, end)
        rich = ActivityRecord(
            "src_b",
            "b1",
            "running",
            "Run",
            start + timedelta(seconds=30),
            end + timedelta(seconds=20),
            distance_meters=6500.0,
            calories_kcal=420.0,
            average_heart_rate=155.0,
        )
        kept, removed = deduplicate_records([sparse, rich], tolerance_seconds=120)
        self.assertEqual(len(kept), 1)
        self.assertEqual(removed, 1)
        self.assertEqual(kept[0].distance_meters, 6500.0)

    def test_google_calendar_api_sink_and_gcalendar_cli_sink(self) -> None:
        requests_log: list[tuple[str, str, Optional[dict[str, Any]]]] = []

        def transport(
            method: str,
            url: str,
            headers: dict[str, str],
            body: Optional[bytes],
            timeout: float,
        ) -> HttpResponse:
            parsed_body = json.loads(body.decode("utf-8")) if body else None
            requests_log.append((method, url, parsed_body))
            if url.endswith("/users/me/calendarList?maxResults=250"):
                return HttpResponse(
                    200,
                    {},
                    json.dumps(
                        {
                            "items": [
                                {
                                    "id": "cal_1",
                                    "summary": "Activities",
                                    "timeZone": "Europe/London",
                                    "accessRole": "owner",
                                }
                            ]
                        }
                    ).encode("utf-8"),
                )
            if method == "POST" and "/events" in url:
                return HttpResponse(
                    200,
                    {},
                    json.dumps(
                        {
                            "id": "evt_100",
                            "summary": parsed_body["summary"],
                            "start": parsed_body["start"],
                            "end": parsed_body["end"],
                            "extendedProperties": parsed_body["extendedProperties"],
                            "htmlLink": "https://calendar.google.com/event?eid=100",
                        }
                    ).encode("utf-8"),
                )
            return HttpResponse(200, {}, b"{}")

        sink = GoogleCalendarApiSink(
            token_provider=StaticTokenProvider("tok"),
            http_client=HttpClient(transport=transport, max_retries=0),
        )
        cals = sink.list_calendars()
        self.assertEqual(len(cals), 1)
        self.assertEqual(cals[0].summary, "Activities")

        start = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)
        spec = CalendarEventSpec(
            sync_key="act_abc123",
            content_hash="hash_1",
            source="google_health_api",
            kind=ActivityRecord("s", "1", "running", "Run", start, start + timedelta(minutes=30)).kind,
            calendar_id="cal_1",
            calendar_name="Activities",
            summary="🏃 Run · 30m",
            description="Activity: Run\nSync Key: act_abc123",
            start=start,
            end=start + timedelta(minutes=30),
            disable_reminders=True,
        )
        created = sink.create_event(spec)
        self.assertEqual(created.event_id, "evt_100")
        self.assertEqual(created.sync_key, "act_abc123")
        post_body = requests_log[-1][2]
        assert post_body is not None
        self.assertEqual(post_body["reminders"], {"useDefault": False, "overrides": []})
        self.assertEqual(post_body["extendedProperties"]["private"]["healthSyncKey"], "act_abc123")

        def fake_runner(cmd: list[str]) -> tuple[int, str, str]:
            if cmd[1:3] == ["readonly", "calendars"]:
                return 0, json.dumps([{"id": "c1", "summary": "Sleep", "accessRole": "owner", "timeZone": "Europe/London"}]), ""
            if cmd[1:3] == ["mutate", "create"]:
                return 0, "Created event\nID: cli_evt_9\nLink: https://calendar.google.com/event?eid=9\n", ""
            return 0, "[]", ""

        cli_sink = GCalendarCliSink(runner=fake_runner)
        self.assertEqual(cli_sink.list_calendars()[0].summary, "Sleep")
        cli_ev = cli_sink.create_event(spec)
        self.assertEqual(cli_ev.event_id, "cli_evt_9")

    def test_http_retry_and_oauth_invalid_grant_hint(self) -> None:
        attempts = 0
        sleeps: list[float] = []

        def flaky_transport(
            method: str,
            url: str,
            headers: dict[str, str],
            body: Optional[bytes],
            timeout: float,
        ) -> HttpResponse:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return HttpResponse(429, {"retry-after": "1"}, b"rate limited")
            return HttpResponse(200, {}, b'{"ok": true}')

        client = HttpClient(transport=flaky_transport, max_retries=2, sleep_fn=sleeps.append)
        self.assertEqual(client.request_json("GET", "https://example.test/x"), {"ok": True})
        self.assertEqual(attempts, 2)
        self.assertEqual(sleeps, [1.0])

        verifier, challenge = generate_pkce_pair()
        self.assertNotEqual(verifier, challenge)
        self.assertGreater(len(verifier), 32)

        def expired_transport(
            method: str,
            url: str,
            headers: dict[str, str],
            body: Optional[bytes],
            timeout: float,
        ) -> HttpResponse:
            return HttpResponse(
                400,
                {},
                b'{"error": "invalid_grant", "error_description": "Token has been expired or revoked."}',
            )

        oauth = GoogleOAuthManager(
            http_client=HttpClient(transport=expired_transport, max_retries=0),
            client_credentials=ClientCredentials("cid", "csec"),
        )
        auth_url = oauth.build_authorization_url(
            redirect_uri="http://127.0.0.1:9999/callback",
            state="st1",
            code_challenge=challenge,
            scopes=["https://www.googleapis.com/auth/googlehealth.sleep.readonly"],
        )
        self.assertNotIn("include_granted_scopes", auth_url)
        with self.assertRaises(AuthError) as ctx:
            oauth.refresh_access_token("bad_refresh_token")
        self.assertIn("7 days", str(ctx.exception))

    def test_cli_init_config_and_inspect_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            zip_path = create_sample_health_connect_zip(Path(tmp) / "hc.zip")

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc1 = cli_main(["init-config", "--output", str(cfg_path), "--provider", "google_drive_hc"])
            self.assertEqual(rc1, 0)
            self.assertTrue(cfg_path.exists())
            parsed_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(parsed_cfg["source"]["provider"], "google_drive_hc")

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_main(["inspect-export", str(zip_path), "--json"])
            self.assertEqual(rc2, 0)
            inspected = json.loads(buf2.getvalue())
            self.assertEqual(inspected["counts"]["exercise_session_record_table"], 1)

    def test_config_example_and_env_overrides(self) -> None:
        cfg = load_config("config.example.json")
        self.assertEqual(cfg.timezone, "Europe/London")
        self.assertEqual(cfg.source.provider, "google_health_api")
        prev_overrides = os.environ.get("HEALTH_CAL_ACTIVITY_OVERRIDES")
        try:
            os.environ["HEALTH_CAL_ACTIVITY_OVERRIDES"] = json.dumps({"biking": "Cycling"})
            cfg_env = load_config("config.example.json")
            self.assertEqual(cfg_env.calendars.activity_overrides, {"biking": "Cycling"})
        finally:
            if prev_overrides is None:
                os.environ.pop("HEALTH_CAL_ACTIVITY_OVERRIDES", None)
            else:
                os.environ["HEALTH_CAL_ACTIVITY_OVERRIDES"] = prev_overrides


if __name__ == "__main__":
    unittest.main()
