from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from health_cal_sync.config import TakeoutConfig
from health_cal_sync.models import ActivityRecord, HealthRecord, SleepRecord, SyncStats
from health_cal_sync.sources.takeout import TakeoutSource
from health_cal_sync.sources.webhook import WebhookServer, parse_webhook_payload


class TestTakeoutAndWebhook(unittest.TestCase):
    def test_fitbit_and_google_fit_takeout_parsing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fitbit_dir = root / "Takeout" / "Fitbit" / "Global Export Data"
            fit_dir = root / "Takeout" / "Fit" / "All Sessions"
            fitbit_dir.mkdir(parents=True)
            fit_dir.mkdir(parents=True)

            (fitbit_dir / "exercise-0.json").write_text(
                json.dumps(
                    [
                        {
                            "logId": 99001,
                            "activityName": "Run",
                            "startTime": "12/10/26 07:15:00",
                            "duration": 1800000,
                            "distance": 5.5,
                            "distanceUnit": "Kilometer",
                            "calories": 360,
                            "steps": 4800,
                            "averageHeartRate": 152,
                        }
                    ]
                ),
                encoding="utf-8",
            )
            (fitbit_dir / "sleep-2026-12-01.json").write_text(
                json.dumps(
                    [
                        {
                            "logId": 88001,
                            "startTime": "2026-12-09T23:15:00.000",
                            "endTime": "2026-12-10T06:45:00.000",
                            "duration": 27000000,
                            "efficiency": 91,
                            "minutesAsleep": 410,
                            "minutesAwake": 40,
                            "mainSleep": True,
                            "levels": {
                                "summary": {
                                    "deep": {"minutes": 90, "count": 4},
                                    "light": {"minutes": 230, "count": 18},
                                    "rem": {"minutes": 90, "count": 5},
                                    "wake": {"minutes": 40, "count": 9},
                                },
                                "data": [
                                    {"dateTime": "2026-12-09T23:15:00.000", "level": "light", "seconds": 1800},
                                    {"dateTime": "2026-12-09T23:45:00.000", "level": "deep", "seconds": 1800},
                                ],
                            },
                        }
                    ]
                ),
                encoding="utf-8",
            )
            (fit_dir / "2026-12-10_bike.json").write_text(
                json.dumps(
                    {
                        "session": [
                            {
                                "id": "fit_bike_1",
                                "name": "Evening Commute",
                                "startTimeMillis": str(
                                    int(datetime(2026, 12, 10, 17, 0, tzinfo=timezone.utc).timestamp() * 1000)
                                ),
                                "endTimeMillis": str(
                                    int(datetime(2026, 12, 10, 17, 30, tzinfo=timezone.utc).timestamp() * 1000)
                                ),
                                "fitnessActivity": 1,
                            }
                        ],
                        "aggregate": [
                            {
                                "metricName": "com.google.distance.delta",
                                "point": [{"value": [{"fpVal": 9200.0}]}],
                            },
                            {
                                "metricName": "com.google.calories.expended",
                                "point": [{"value": [{"fpVal": 280.0}]}],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (fit_dir / "2026-12-08_sleep.json").write_text(
                json.dumps(
                    {
                        "id": "fit_sleep_1",
                        "startTime": "2026-12-08T23:00:00Z",
                        "endTime": "2026-12-09T07:00:00Z",
                        "fitnessActivity": 72,
                    }
                ),
                encoding="utf-8",
            )

            source = TakeoutSource(TakeoutConfig(path=str(root), default_timezone="Europe/London"))
            since = datetime(2026, 12, 8, 0, 0, tzinfo=timezone.utc)
            until = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)

            activities = source.fetch_activities(since, until)
            sleeps = source.fetch_sleep(since, until)
            self.assertEqual(len(activities), 2)
            self.assertEqual({a.activity_type for a in activities}, {"running", "biking"})
            self.assertEqual(len(sleeps), 2)

    def test_webhook_payload_variants(self) -> None:
        hc_payload = {
            "exercises": [
                {
                    "id": "w1",
                    "exerciseType": "WALKING",
                    "startTime": "2026-12-10T12:00:00Z",
                    "endTime": "2026-12-10T12:35:00Z",
                    "distanceMeters": 2900,
                }
            ],
            "sleep": [
                {
                    "id": "s1",
                    "startTime": "2026-12-09T23:30:00Z",
                    "endTime": "2026-12-10T07:00:00Z",
                    "stages": [
                        {
                            "stage": 5,
                            "startTime": "2026-12-10T01:00:00Z",
                            "endTime": "2026-12-10T02:30:00Z",
                        }
                    ],
                }
            ],
        }
        parsed = parse_webhook_payload(hc_payload, default_timezone="Europe/London")
        self.assertEqual(len(parsed), 2)
        self.assertIsInstance(parsed[0], ActivityRecord)
        self.assertIsInstance(parsed[1], SleepRecord)

        gha_payload = {
            "dataPoints": [
                {
                    "dataPointName": "users/me/dataTypes/exercise/dataPoints/dp1",
                    "exercise": {
                        "interval": {
                            "startTime": "2026-12-10T14:00:00Z",
                            "endTime": "2026-12-10T14:40:00Z",
                        },
                        "exerciseType": "HIKING",
                    },
                }
            ]
        }
        parsed_gha = parse_webhook_payload(gha_payload)
        self.assertEqual(len(parsed_gha), 1)
        self.assertEqual(parsed_gha[0].activity_type, "hiking")

    def test_webhook_http_server_auth_and_dispatch(self) -> None:
        received: list[HealthRecord] = []

        def on_records(records: list[HealthRecord]) -> SyncStats:
            received.extend(records)
            return SyncStats(created=len(records))

        server = WebhookServer(
            host="127.0.0.1",
            port=0,
            sync_callback=on_records,
            default_timezone="Europe/London",
            secret="super-secret-token",
        )
        status_hz, body_hz = server.handle_request("GET", "/healthz", {})
        self.assertEqual(status_hz, 200)
        self.assertEqual(body_hz["status"], "ok")

        status_404, _ = server.handle_request("GET", "/missing", {})
        self.assertEqual(status_404, 404)

        body = json.dumps(
            {
                "kind": "activity",
                "id": "wh_1",
                "activityType": "running",
                "startTime": "2026-12-10T08:00:00Z",
                "endTime": "2026-12-10T08:30:00Z",
            }
        ).encode("utf-8")

        status_401, _ = server.handle_request("POST", "/webhook/health-connect", {}, body)
        self.assertEqual(status_401, 401)

        status_400, _ = server.handle_request(
            "POST",
            "/webhook/health-connect",
            {"Authorization": "Bearer super-secret-token"},
            b"{bad json",
        )
        self.assertEqual(status_400, 400)

        status_200, body_200 = server.handle_request(
            "POST",
            "/webhook/health-connect",
            {"Authorization": "Bearer super-secret-token"},
            body,
        )
        self.assertEqual(status_200, 200)
        self.assertEqual(body_200["accepted"], 1)
        self.assertEqual(len(received), 1)

        status_key, body_key = server.handle_request(
            "POST",
            "/webhook",
            {"x-api-key": "super-secret-token"},
            body,
        )
        self.assertEqual(status_key, 200)
        self.assertEqual(body_key["accepted"], 1)
        self.assertEqual(len(received), 2)

        raw_http_req = (
            b"POST /webhook/health-connect HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"X-API-Key: super-secret-token\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
            + body
        )

        class FakeSocket:
            def __init__(self, data: bytes) -> None:
                self._in = io.BytesIO(data)
                self._out = io.BytesIO()

            def makefile(self, mode: str, *_args: Any, **_kwargs: Any) -> io.BytesIO:
                if "r" in mode:
                    return self._in
                return self._out

            def sendall(self, data: bytes) -> None:
                self._out.write(data)

            def close(self) -> None:
                return

        handler_cls = server.make_handler_class()
        fake_sock = FakeSocket(raw_http_req)
        handler_cls(fake_sock, ("127.0.0.1", 55555), None)
        wire_resp = fake_sock._out.getvalue().decode("utf-8")
        self.assertIn("200 OK", wire_resp)
        self.assertIn('"accepted": 1', wire_resp)
        self.assertEqual(len(received), 3)


if __name__ == "__main__":
    unittest.main()
