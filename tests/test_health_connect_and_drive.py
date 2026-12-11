from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from health_cal_sync.auth import StaticTokenProvider
from health_cal_sync.config import GoogleDriveHcConfig, HealthConnectDbConfig
from health_cal_sync.http_client import HttpClient, HttpResponse
from health_cal_sync.sources.google_drive_hc import GoogleDriveHealthConnectSource
from health_cal_sync.sources.health_connect_db import (
    HealthConnectDbSource,
    inspect_export_database,
)


def create_sample_health_connect_zip(target_zip: Path) -> Path:
    db_path = target_zip.parent / "health_connect_export.db"
    conn = sqlite3.connect(db_path)
    with conn:
        conn.executescript(
            """
            CREATE TABLE application_info_table (
                row_id INTEGER PRIMARY KEY,
                package_name TEXT,
                app_name TEXT
            );
            CREATE TABLE exercise_session_record_table (
                row_id INTEGER PRIMARY KEY,
                uuid BLOB,
                start_time INTEGER,
                end_time INTEGER,
                start_zone_offset INTEGER,
                end_zone_offset INTEGER,
                exercise_type INTEGER,
                title TEXT,
                notes TEXT,
                app_info_id INTEGER
            );
            CREATE TABLE distance_record_table (
                row_id INTEGER PRIMARY KEY,
                start_time INTEGER,
                end_time INTEGER,
                distance REAL,
                app_info_id INTEGER
            );
            CREATE TABLE active_calories_burned_record_table (
                row_id INTEGER PRIMARY KEY,
                start_time INTEGER,
                end_time INTEGER,
                energy REAL,
                app_info_id INTEGER
            );
            CREATE TABLE steps_record_table (
                row_id INTEGER PRIMARY KEY,
                start_time INTEGER,
                end_time INTEGER,
                count INTEGER,
                app_info_id INTEGER
            );
            CREATE TABLE heart_rate_record_table (
                row_id INTEGER PRIMARY KEY,
                app_info_id INTEGER
            );
            CREATE TABLE heart_rate_record_series_table (
                parent_key INTEGER,
                epoch_millis INTEGER,
                beats_per_minute INTEGER
            );
            CREATE TABLE sleep_session_record_table (
                row_id INTEGER PRIMARY KEY,
                uuid BLOB,
                start_time INTEGER,
                end_time INTEGER,
                start_zone_offset INTEGER,
                end_zone_offset INTEGER,
                title TEXT,
                notes TEXT,
                app_info_id INTEGER
            );
            CREATE TABLE sleep_stages_table (
                parent_key INTEGER,
                stage_start_time INTEGER,
                stage_end_time INTEGER,
                stage_type INTEGER
            );
            """
        )
        run_start = int(datetime(2026, 12, 10, 7, 30, tzinfo=timezone.utc).timestamp() * 1000)
        run_end = int(datetime(2026, 12, 10, 8, 10, tzinfo=timezone.utc).timestamp() * 1000)
        slp_start = int(datetime(2026, 12, 9, 23, 0, tzinfo=timezone.utc).timestamp() * 1000)
        slp_mid1 = int(datetime(2026, 12, 10, 1, 0, tzinfo=timezone.utc).timestamp() * 1000)
        slp_mid2 = int(datetime(2026, 12, 10, 3, 0, tzinfo=timezone.utc).timestamp() * 1000)
        slp_mid3 = int(datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc).timestamp() * 1000)
        slp_end = int(datetime(2026, 12, 10, 6, 30, tzinfo=timezone.utc).timestamp() * 1000)

        conn.execute(
            "INSERT INTO application_info_table VALUES (1, 'com.fitbit.FitbitMobile', 'Fitbit')"
        )
        conn.execute(
            "INSERT INTO exercise_session_record_table VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (10, b"\x01\x02\x03\x04", run_start, run_end, 0, 0, 33, "Port Meadow Run", "Felt great", 1),
        )
        conn.execute(
            "INSERT INTO distance_record_table VALUES (1, ?, ?, 8120.5, 1)",
            (run_start, run_end),
        )
        conn.execute(
            "INSERT INTO active_calories_burned_record_table VALUES (1, ?, ?, 485000.0, 1)",
            (run_start, run_end),
        )
        conn.execute(
            "INSERT INTO steps_record_table VALUES (1, ?, ?, 7420, 1)",
            (run_start, run_end),
        )
        conn.execute("INSERT INTO heart_rate_record_table VALUES (100, 1)")
        conn.execute(
            "INSERT INTO heart_rate_record_series_table VALUES (100, ?, 150), (100, ?, 160)",
            (run_start + 60000, run_start + 120000),
        )
        conn.execute(
            "INSERT INTO sleep_session_record_table VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (20, b"\xaa\xbb\xcc\xdd", slp_start, slp_end, 0, 0, None, "Good rest", 1),
        )
        conn.executemany(
            "INSERT INTO sleep_stages_table VALUES (?, ?, ?, ?)",
            [
                (20, slp_start, slp_mid1, 4),
                (20, slp_mid1, slp_mid2, 5),
                (20, slp_mid2, slp_mid3, 6),
                (20, slp_mid3, slp_end, 4),
            ],
        )
    conn.close()

    with zipfile.ZipFile(target_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(db_path, arcname="health_connect_export.db")
    db_path.unlink()
    return target_zip


class TestHealthConnectDbAndDrive(unittest.TestCase):
    def test_parse_zip_export_and_enrich_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = create_sample_health_connect_zip(Path(tmp) / "health_connect_export.zip")
            info = inspect_export_database(zip_path)
            self.assertEqual(info["counts"]["exercise_session_record_table"], 1)
            self.assertEqual(info["counts"]["sleep_session_record_table"], 1)
            self.assertEqual(info["apps"], ["Fitbit"])

            source = HealthConnectDbSource(
                config=HealthConnectDbConfig(path=str(zip_path), enrich_metrics=True),
                default_timezone="Europe/London",
            )
            since = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)
            until = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)

            activities = source.fetch_activities(since, until)
            self.assertEqual(len(activities), 1)
            run = activities[0]
            self.assertEqual(run.activity_type, "running")
            self.assertEqual(run.display_name, "Port Meadow Run")
            self.assertAlmostEqual(run.distance_meters or 0.0, 8120.5)
            self.assertAlmostEqual(run.calories_kcal or 0.0, 485.0)
            self.assertEqual(run.steps, 7420)
            self.assertAlmostEqual(run.average_heart_rate or 0.0, 155.0)
            self.assertEqual(run.origin_app, "Fitbit")

            sleeps = source.fetch_sleep(since, until)
            self.assertEqual(len(sleeps), 1)
            slp = sleeps[0]
            self.assertEqual(len(slp.stages), 4)
            stage_mins = slp.computed_stage_minutes()
            self.assertEqual(stage_mins["deep"], 120.0)
            self.assertEqual(stage_mins["rem"], 120.0)
            self.assertEqual(stage_mins["light"], 210.0)

    def test_google_drive_hc_download_and_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sample_zip = create_sample_health_connect_zip(Path(tmp) / "src.zip")
            zip_bytes = sample_zip.read_bytes()
            downloads = 0

            def transport(
                method: str,
                url: str,
                headers: dict[str, str],
                body: Optional[bytes],
                timeout: float,
            ) -> HttpResponse:
                nonlocal downloads
                if "alt=media" in url:
                    downloads += 1
                    return HttpResponse(200, {}, zip_bytes)
                payload = {
                    "files": [
                        {
                            "id": "file_123",
                            "name": "health_connect_export.zip",
                            "modifiedTime": "2026-12-10T09:00:00Z",
                            "md5Checksum": "abcdef1234567890",
                            "size": str(len(zip_bytes)),
                        }
                    ]
                }
                return HttpResponse(200, {}, json.dumps(payload).encode("utf-8"))

            cfg = GoogleDriveHcConfig(cache_dir=str(Path(tmp) / "cache"))
            source = GoogleDriveHealthConnectSource(
                token_provider=StaticTokenProvider("tok"),
                config=cfg,
                default_timezone="Europe/London",
                http_client=HttpClient(transport=transport, max_retries=0),
            )
            since = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)
            until = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)

            acts = source.fetch_activities(since, until)
            sleeps = source.fetch_sleep(since, until)
            self.assertEqual(len(acts), 1)
            self.assertEqual(len(sleeps), 1)
            self.assertEqual(downloads, 1)

            source2 = GoogleDriveHealthConnectSource(
                token_provider=StaticTokenProvider("tok"),
                config=cfg,
                default_timezone="Europe/London",
                http_client=HttpClient(transport=transport, max_retries=0),
            )
            source2.download_latest_export()
            self.assertEqual(downloads, 1)


if __name__ == "__main__":
    unittest.main()
