from __future__ import annotations

import json
import unittest
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Optional

from health_cal_sync.auth import StaticTokenProvider
from health_cal_sync.config import GoogleHealthApiConfig
from health_cal_sync.http_client import ApiError, HttpClient, HttpResponse
from health_cal_sync.sources.google_health_api import GoogleHealthApiSource


class TestGoogleHealthApiSource(unittest.TestCase):
    def test_reconcile_pagination_and_strict_sleep_end_time_filter(self) -> None:
        calls: list[tuple[str, str]] = []

        def transport(
            method: str,
            url: str,
            headers: dict[str, str],
            body: Optional[bytes],
            timeout: float,
        ) -> HttpResponse:
            calls.append((method, url))
            parsed = urllib.parse.urlparse(url)
            qs = urllib.parse.parse_qs(parsed.query)

            if "/dataTypes/exercise/dataPoints:reconcile" in parsed.path:
                self.assertIn("exercise.interval.civil_start_time", qs["filter"][0])
                self.assertNotIn("exercise.interval.start_time", qs["filter"][0])
                self.assertNotIn("Z", qs["filter"][0])
                self.assertEqual(qs["pageSize"][0], "25")
                self.assertEqual(qs["dataSourceFamily"][0], "users/me/dataSourceFamilies/all-sources")
                if qs.get("pageToken") == ["tok_2"]:
                    payload: dict[str, Any] = {
                        "dataPoints": [
                            {
                                "dataPointName": "users/me/dataTypes/exercise/dataPoints/ex2",
                                "dataSource": {"platform": "PIXEL_WATCH"},
                                "exercise": {
                                    "interval": {
                                        "startTime": "2026-12-10T17:00:00Z",
                                        "startUtcOffset": "0s",
                                        "endTime": "2026-12-10T17:45:00Z",
                                        "endUtcOffset": "0s",
                                    },
                                    "exerciseType": "BIKING",
                                    "displayName": "Bike",
                                    "metricsSummary": {
                                        "caloriesKcal": 310,
                                        "distanceMillimeters": "15200000",
                                        "averageHeartRateBeatsPerMinute": 141,
                                    },
                                },
                            }
                        ]
                    }
                else:
                    payload = {
                        "nextPageToken": "tok_2",
                        "dataPoints": [
                            {
                                "dataPointName": "users/me/dataTypes/exercise/dataPoints/ex1",
                                "dataSource": {"platform": "FITBIT", "recordingMethod": "ACTIVELY_MEASURED"},
                                "exercise": {
                                    "interval": {
                                        "startTime": "2026-12-10T07:00:00Z",
                                        "startUtcOffset": "3600s",
                                        "endTime": "2026-12-10T07:35:00Z",
                                        "endUtcOffset": "3600s",
                                    },
                                    "exerciseType": "RUNNING",
                                    "displayName": "Run",
                                    "activeDuration": "2040s",
                                    "metricsSummary": {
                                        "caloriesKcal": 412.5,
                                        "distanceMillimeters": 7000000,
                                        "steps": "5900",
                                        "averageHeartRateBeatsPerMinute": 158,
                                    },
                                },
                            }
                        ],
                    }
                return HttpResponse(200, {}, json.dumps(payload).encode("utf-8"))

            if "/dataTypes/sleep/dataPoints:reconcile" in parsed.path:
                self.assertIn("sleep.interval.end_time", qs["filter"][0])
                self.assertNotIn("sleep.interval.start_time", qs["filter"][0])
                payload = {
                    "dataPoints": [
                        {
                            "dataPointName": "users/me/dataTypes/sleep/dataPoints/slp1",
                            "dataSource": {"platform": "PIXEL_WATCH"},
                            "sleep": {
                                "interval": {
                                    "startTime": "2026-12-09T23:00:00Z",
                                    "startUtcOffset": "0s",
                                    "endTime": "2026-12-10T06:45:00Z",
                                    "endUtcOffset": "0s",
                                },
                                "type": "stages",
                                "metadata": {"mainSleep": True, "processed": True},
                                "summary": {
                                    "minutesAsleep": "430",
                                    "minutesAwake": "35",
                                    "stagesSummary": [
                                        {"type": "DEEP", "minutes": "95", "count": "4"},
                                        {"type": "REM", "minutes": "105", "count": "5"},
                                        {"type": "LIGHT", "minutes": "230", "count": "20"},
                                        {"type": "AWAKE", "minutes": "35", "count": "10"},
                                    ],
                                },
                                "stages": [
                                    {
                                        "startTime": "2026-12-09T23:00:00Z",
                                        "startUtcOffset": "0s",
                                        "endTime": "2026-12-10T01:00:00Z",
                                        "endUtcOffset": "0s",
                                        "type": "LIGHT",
                                    },
                                    {
                                        "startTime": "2026-12-10T01:00:00Z",
                                        "startUtcOffset": "0s",
                                        "endTime": "2026-12-10T02:35:00Z",
                                        "endUtcOffset": "0s",
                                        "type": "DEEP",
                                    },
                                ],
                            },
                        },
                        {
                            "dataPointName": "users/me/dataTypes/sleep/dataPoints/slp_nap",
                            "sleep": {
                                "interval": {
                                    "startTime": "2026-12-10T14:00:00Z",
                                    "startUtcOffset": "0s",
                                    "endTime": "2026-12-10T14:50:00Z",
                                    "endUtcOffset": "0s",
                                },
                                "type": "CLASSIC",
                                "metadata": {"nap": True, "processed": True},
                            },
                        },
                    ]
                }
                return HttpResponse(200, {}, json.dumps(payload).encode("utf-8"))

            return HttpResponse(404, {}, b"{}")

        http = HttpClient(transport=transport, max_retries=0)
        source = GoogleHealthApiSource(
            token_provider=StaticTokenProvider("tok"),
            config=GoogleHealthApiConfig(),
            default_timezone="Europe/London",
            http_client=http,
        )
        since = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)
        until = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)

        acts = source.fetch_activities(since, until)
        self.assertEqual(len(acts), 2)
        self.assertEqual(acts[0].activity_type, "running")
        self.assertAlmostEqual(acts[0].distance_meters or 0.0, 7000.0)
        self.assertEqual(acts[0].steps, 5900)
        self.assertEqual(acts[0].start.utcoffset().total_seconds(), 3600)
        self.assertEqual(acts[1].activity_type, "biking")
        self.assertAlmostEqual(acts[1].distance_meters or 0.0, 15200.0)

        sleeps = source.fetch_sleep(since, until)
        self.assertEqual(len(sleeps), 2)
        self.assertEqual(sleeps[0].minutes_asleep, 430.0)
        self.assertEqual(sleeps[0].stage_minutes["deep"], 95.0)
        self.assertEqual(len(sleeps[0].stages), 2)
        self.assertEqual(sleeps[0].stages[1].stage.value, "deep")
        self.assertFalse(sleeps[0].is_nap)
        self.assertTrue(sleeps[1].is_nap)
        self.assertEqual(len(calls), 3)

    def test_identity_check_and_short_data_source_family_normalization(self) -> None:
        seen_urls: list[str] = []

        def transport(
            method: str,
            url: str,
            headers: dict[str, str],
            body: Optional[bytes],
            timeout: float,
        ) -> HttpResponse:
            seen_urls.append(url)
            if url.endswith("/users/me/identity"):
                return HttpResponse(
                    400,
                    {},
                    b'{"error": {"code": 400, "message": "Account not linked", "details": [{"reason": "ACCOUNT_NOT_LINKED"}]}}',
                )
            return HttpResponse(200, {}, b'{"dataPoints": []}')

        source = GoogleHealthApiSource(
            token_provider=StaticTokenProvider("tok"),
            config=GoogleHealthApiConfig(data_source_family="google-wearables"),
            http_client=HttpClient(transport=transport, max_retries=0),
        )
        with self.assertRaises(ApiError) as ctx:
            source.get_identity()
        self.assertIn("ACCOUNT_NOT_LINKED", str(ctx.exception))

        source.fetch_activities(
            datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc),
        )
        self.assertIn("dataSourceFamily=users%2Fme%2FdataSourceFamilies%2Fgoogle-wearables", seen_urls[-1])

    def test_exercise_civil_window_handles_travel_east_and_west(self) -> None:
        captured_filters: list[str] = []

        def transport(
            method: str,
            url: str,
            headers: dict[str, str],
            body: Optional[bytes],
            timeout: float,
        ) -> HttpResponse:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            captured_filters.append(qs["filter"][0])
            payload = {
                "dataPoints": [
                    {
                        "dataPointName": "users/me/dataTypes/exercise/dataPoints/tokyo_run",
                        "exercise": {
                            "interval": {
                                "startTime": "2026-12-11T09:00:00Z",
                                "startUtcOffset": "32400s",
                                "endTime": "2026-12-11T09:40:00Z",
                                "endUtcOffset": "32400s",
                            },
                            "exerciseType": "RUNNING",
                        },
                    },
                    {
                        "dataPointName": "users/me/dataTypes/exercise/dataPoints/too_old",
                        "exercise": {
                            "interval": {
                                "startTime": "2026-12-10T01:00:00Z",
                                "startUtcOffset": "0s",
                                "endTime": "2026-12-10T01:30:00Z",
                                "endUtcOffset": "0s",
                            },
                            "exerciseType": "WALKING",
                        },
                    },
                ]
            }
            return HttpResponse(200, {}, json.dumps(payload).encode("utf-8"))

        source = GoogleHealthApiSource(
            token_provider=StaticTokenProvider("tok"),
            config=GoogleHealthApiConfig(),
            default_timezone="Europe/London",
            http_client=HttpClient(transport=transport, max_retries=0),
        )
        since = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)
        until = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
        acts = source.fetch_activities(since, until)

        self.assertIn("2026-12-12T00:00:00", captured_filters[0])
        self.assertIn("2026-12-10T12:00:00", captured_filters[0])
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0].start.isoformat(), "2026-12-11T18:00:00+09:00")

    def test_reconcile_404_falls_back_to_list_endpoint(self) -> None:
        seen_paths: list[str] = []

        def transport(
            method: str,
            url: str,
            headers: dict[str, str],
            body: Optional[bytes],
            timeout: float,
        ) -> HttpResponse:
            path = urllib.parse.urlparse(url).path
            seen_paths.append(path)
            if path.endswith(":reconcile"):
                return HttpResponse(404, {}, b'{"error": {"message": "not found"}}')
            payload = {
                "dataPoints": [
                    {
                        "name": "users/me/dataTypes/exercise/dataPoints/fallback1",
                        "exercise": {
                            "interval": {
                                "startTime": "2026-12-10T10:00:00Z",
                                "endTime": "2026-12-10T10:30:00Z",
                            },
                            "exerciseType": "WALKING",
                        },
                    }
                ]
            }
            return HttpResponse(200, {}, json.dumps(payload).encode("utf-8"))

        source = GoogleHealthApiSource(
            token_provider=StaticTokenProvider("tok"),
            config=GoogleHealthApiConfig(use_reconcile=True),
            http_client=HttpClient(transport=transport, max_retries=0),
        )
        acts = source.fetch_activities(
            datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0].activity_type, "walking")
        self.assertEqual(len(seen_paths), 2)
        self.assertTrue(seen_paths[0].endswith(":reconcile"))
        self.assertTrue(seen_paths[1].endswith("/dataPoints"))


if __name__ == "__main__":
    unittest.main()
