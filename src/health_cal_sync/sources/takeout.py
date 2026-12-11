from __future__ import annotations

import json
import tempfile
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from health_cal_sync.config import HealthConnectDbConfig, TakeoutConfig
from health_cal_sync.enums import (
    GOOGLE_FIT_SLEEP_CODES,
    format_activity_name,
    normalize_activity_type,
    normalize_google_fit_activity,
    normalize_sleep_stage,
)
from health_cal_sync.models import ActivityRecord, SleepRecord, SleepStage
from health_cal_sync.sources.base import (
    parse_epoch_value,
    parse_fitbit_timestamp,
    parse_rfc3339,
    safe_float,
    safe_int,
    within_window,
)
from health_cal_sync.sources.health_connect_db import HealthConnectDbSource


class TakeoutSource:
    name = "takeout"

    def __init__(self, config: TakeoutConfig, default_timezone: Optional[str] = None) -> None:
        self._cfg = config
        self._default_tz = default_timezone or config.default_timezone

    def fetch_activities(self, since: datetime, until: datetime) -> list[ActivityRecord]:
        activities, _ = self._load_all(since, until)
        return activities

    def fetch_sleep(self, since: datetime, until: datetime) -> list[SleepRecord]:
        _, sleep_records = self._load_all(since, until)
        return sleep_records

    def _load_all(
        self,
        since: datetime,
        until: datetime,
    ) -> tuple[list[ActivityRecord], list[SleepRecord]]:
        root = Path(self._cfg.path)
        if not root.exists():
            raise FileNotFoundError(f"Takeout path not found: {root}")

        if root.is_file() and zipfile.is_zipfile(root):
            with tempfile.TemporaryDirectory(prefix="takeout_") as tmp_dir:
                with zipfile.ZipFile(root, "r") as zf:
                    zf.extractall(tmp_dir)
                return self._walk_directory(Path(tmp_dir), since, until)
        if root.is_file():
            return self._parse_single_file(root, since, until)
        return self._walk_directory(root, since, until)

    def _walk_directory(
        self,
        root: Path,
        since: datetime,
        until: datetime,
    ) -> tuple[list[ActivityRecord], list[SleepRecord]]:
        activities: list[ActivityRecord] = []
        sleeps: list[SleepRecord] = []

        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            acts, slps = self._parse_single_file(path, since, until)
            activities.extend(acts)
            sleeps.extend(slps)
        return activities, sleeps

    def _parse_single_file(
        self,
        path: Path,
        since: datetime,
        until: datetime,
    ) -> tuple[list[ActivityRecord], list[SleepRecord]]:
        lower_name = path.name.lower()
        lower_full = str(path).lower()

        if lower_name.endswith(".db") or (
            lower_name.endswith(".zip") and "health_connect" in lower_name
        ):
            hc_source = HealthConnectDbSource(
                config=HealthConnectDbConfig(path=str(path), enrich_metrics=True),
                default_timezone=self._default_tz,
                source_label=self.name,
            )
            return hc_source.fetch_activities(since, until), hc_source.fetch_sleep(since, until)

        if not lower_name.endswith(".json"):
            return [], []

        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return [], []

        if lower_name.startswith("exercise-") and isinstance(payload, list):
            return self._parse_fitbit_exercises(payload, since, until), []
        if lower_name.startswith("sleep-") and isinstance(payload, list):
            return [], self._parse_fitbit_sleep(payload, since, until)
        if "all sessions" in lower_full or _looks_like_google_fit_session(payload):
            return self._parse_google_fit_session_file(payload, since, until)

        if isinstance(payload, list) and payload and isinstance(payload[0], dict):
            sample = payload[0]
            if "activityName" in sample and "logId" in sample and "levels" not in sample:
                return self._parse_fitbit_exercises(payload, since, until), []
            if "levels" in sample and ("minutesAsleep" in sample or "timeInBed" in sample):
                return [], self._parse_fitbit_sleep(payload, since, until)

        return [], []

    def _parse_fitbit_exercises(
        self,
        items: list[Any],
        since: datetime,
        until: datetime,
    ) -> list[ActivityRecord]:
        records: list[ActivityRecord] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            start_raw = item.get("startTime") or item.get("originalStartTime")
            dur_ms = safe_float(item.get("duration") or item.get("originalDuration"))
            if not start_raw or not dur_ms or dur_ms <= 0:
                continue
            try:
                start = parse_fitbit_timestamp(str(start_raw), default_tz=self._default_tz)
            except ValueError:
                continue
            end = start + timedelta(milliseconds=dur_ms)
            if not within_window(start, end, since, until):
                continue

            raw_name = str(item.get("activityName") or "Workout")
            slug = normalize_activity_type(raw_name)
            display_name = format_activity_name(slug, raw_name)
            active_ms = safe_float(item.get("activeDuration"))
            distance_m = _fitbit_distance_meters(item.get("distance"), item.get("distanceUnit"))

            records.append(
                ActivityRecord(
                    source=self.name,
                    external_id=f"fitbit_ex_{item.get('logId', '')}" if item.get("logId") else "",
                    activity_type=slug,
                    display_name=display_name,
                    start=start,
                    end=end,
                    active_duration_seconds=(active_ms / 1000.0) if active_ms else None,
                    distance_meters=distance_m,
                    calories_kcal=safe_float(item.get("calories")),
                    steps=safe_int(item.get("steps")),
                    average_heart_rate=safe_float(item.get("averageHeartRate")),
                    elevation_gain_meters=safe_float(item.get("elevationGain")),
                    origin_app="Fitbit Takeout",
                )
            )
        return records

    def _parse_fitbit_sleep(
        self,
        items: list[Any],
        since: datetime,
        until: datetime,
    ) -> list[SleepRecord]:
        records: list[SleepRecord] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            start_raw = item.get("startTime")
            end_raw = item.get("endTime")
            if not start_raw or not end_raw:
                continue
            try:
                start = parse_fitbit_timestamp(str(start_raw), default_tz=self._default_tz)
                end = parse_fitbit_timestamp(str(end_raw), default_tz=self._default_tz)
            except ValueError:
                continue
            if end <= start or not within_window(start, end, since, until):
                continue

            levels = item.get("levels") or {}
            summary = levels.get("summary") or {}
            stage_minutes: dict[str, float] = {}
            if isinstance(summary, dict):
                for raw_stage, details in summary.items():
                    if isinstance(details, dict) and details.get("minutes") is not None:
                        mins = safe_float(details.get("minutes"))
                        if mins and mins > 0:
                            enum_val = normalize_sleep_stage(raw_stage)
                            stage_minutes[enum_val.value] = stage_minutes.get(enum_val.value, 0.0) + mins

            stages: list[SleepStage] = []
            raw_data = levels.get("data") or []
            if isinstance(raw_data, list):
                for entry in raw_data:
                    if not isinstance(entry, dict):
                        continue
                    dt_raw = entry.get("dateTime")
                    sec = safe_float(entry.get("seconds") or entry.get("duration"))
                    if not dt_raw or not sec or sec <= 0:
                        continue
                    try:
                        s_start = parse_fitbit_timestamp(str(dt_raw), default_tz=self._default_tz)
                    except ValueError:
                        continue
                    s_end = s_start + timedelta(seconds=sec)
                    stage_enum = normalize_sleep_stage(entry.get("level"))
                    stages.append(SleepStage(stage=stage_enum, start=s_start, end=s_end))

            raw_main = item.get("mainSleep") if "mainSleep" in item else item.get("isMainSleep")
            is_main = bool(raw_main) if raw_main is not None else None

            records.append(
                SleepRecord(
                    source=self.name,
                    external_id=f"fitbit_slp_{item.get('logId', '')}" if item.get("logId") else "",
                    start=start,
                    end=end,
                    is_main_sleep=is_main,
                    sleep_type=str(item.get("type")) if item.get("type") else None,
                    minutes_asleep=safe_float(item.get("minutesAsleep")),
                    minutes_awake=safe_float(item.get("minutesAwake")),
                    minutes_to_fall_asleep=safe_float(item.get("minutesToFallAsleep")),
                    minutes_after_wakeup=safe_float(item.get("minutesAfterWakeup")),
                    efficiency_percent=safe_float(item.get("efficiency")),
                    stage_minutes=stage_minutes,
                    stages=stages,
                    origin_app="Fitbit Takeout",
                )
            )
        return records

    def _parse_google_fit_session_file(
        self,
        payload: Any,
        since: datetime,
        until: datetime,
    ) -> tuple[list[ActivityRecord], list[SleepRecord]]:
        activities: list[ActivityRecord] = []
        sleeps: list[SleepRecord] = []
        if not isinstance(payload, dict):
            return activities, sleeps

        aggregates = _extract_fit_aggregates(payload.get("aggregate") or [])
        sessions = payload.get("session")
        if isinstance(sessions, list):
            session_list = [s for s in sessions if isinstance(s, dict)]
        else:
            session_list = [payload]

        for session in session_list:
            start_raw = session.get("startTimeMillis") or session.get("startTime")
            end_raw = session.get("endTimeMillis") or session.get("endTime")
            if not start_raw or not end_raw:
                continue
            try:
                start = (
                    parse_epoch_value(start_raw, default_tz=self._default_tz)
                    if str(start_raw).isdigit()
                    else parse_rfc3339(start_raw, default_tz=self._default_tz)
                )
                end = (
                    parse_epoch_value(end_raw, default_tz=self._default_tz)
                    if str(end_raw).isdigit()
                    else parse_rfc3339(end_raw, default_tz=self._default_tz)
                )
            except ValueError:
                continue
            if end <= start or not within_window(start, end, since, until):
                continue

            raw_act = (
                session.get("fitnessActivity")
                if session.get("fitnessActivity") is not None
                else session.get("activityType")
            )
            slug = normalize_google_fit_activity(raw_act)
            is_sleep = slug == "sleep" or (isinstance(raw_act, int) and raw_act in GOOGLE_FIT_SLEEP_CODES)
            ext_id = str(session.get("id") or "")
            app_info = session.get("application") or {}
            origin_app = (
                str(app_info.get("packageName") or app_info.get("name"))
                if isinstance(app_info, dict) and (app_info.get("packageName") or app_info.get("name"))
                else "Google Fit Takeout"
            )

            if is_sleep:
                sleeps.append(
                    SleepRecord(
                        source=self.name,
                        external_id=f"gfit_slp_{ext_id}" if ext_id else "",
                        start=start,
                        end=end,
                        notes=session.get("description"),
                        origin_app=origin_app,
                    )
                )
            else:
                active_ms = safe_float(session.get("activeTimeMillis"))
                activities.append(
                    ActivityRecord(
                        source=self.name,
                        external_id=f"gfit_act_{ext_id}" if ext_id else "",
                        activity_type=slug,
                        display_name=format_activity_name(slug, session.get("name")),
                        start=start,
                        end=end,
                        active_duration_seconds=(active_ms / 1000.0) if active_ms else None,
                        distance_meters=aggregates.get("distance_meters"),
                        calories_kcal=aggregates.get("calories_kcal"),
                        steps=safe_int(aggregates.get("steps")),
                        average_heart_rate=aggregates.get("average_heart_rate"),
                        notes=session.get("description"),
                        origin_app=origin_app,
                    )
                )
        return activities, sleeps


def _looks_like_google_fit_session(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    if "fitnessActivity" in payload and ("startTime" in payload or "startTimeMillis" in payload):
        return True
    sessions = payload.get("session")
    if isinstance(sessions, list) and sessions and isinstance(sessions[0], dict):
        return "startTimeMillis" in sessions[0] or "fitnessActivity" in sessions[0]
    return False


def _fitbit_distance_meters(raw_dist: Any, unit: Any) -> Optional[float]:
    val = safe_float(raw_dist)
    if val is None or val <= 0:
        return None
    u = str(unit or "Kilometer").strip().lower()
    if "mile" in u or u == "mi":
        return val * 1609.344
    if "meter" in u and "kilo" not in u:
        return val
    return val * 1000.0


def _extract_fit_aggregates(aggregates: list[Any]) -> dict[str, float]:
    metrics: dict[str, float] = {}
    if not isinstance(aggregates, list):
        return metrics
    for block in aggregates:
        if not isinstance(block, dict):
            continue
        metric_name = str(block.get("metricName") or "").lower()
        val = safe_float(block.get("floatValue") if block.get("floatValue") is not None else block.get("intValue"))
        if val is None:
            points = block.get("point") or []
            point_vals: list[float] = []
            for pt in points:
                if not isinstance(pt, dict):
                    continue
                for v in pt.get("value") or []:
                    if isinstance(v, dict):
                        pv = safe_float(v.get("fpVal") if v.get("fpVal") is not None else v.get("intVal"))
                        if pv is not None:
                            point_vals.append(pv)
            if point_vals:
                if "heart_rate" in metric_name:
                    val = sum(point_vals) / len(point_vals)
                else:
                    val = sum(point_vals)
        if val is None:
            continue
        if "distance" in metric_name:
            metrics["distance_meters"] = metrics.get("distance_meters", 0.0) + val
        elif "calories" in metric_name:
            metrics["calories_kcal"] = metrics.get("calories_kcal", 0.0) + val
        elif "step_count" in metric_name:
            metrics["steps"] = metrics.get("steps", 0.0) + val
        elif "heart_rate" in metric_name:
            metrics["average_heart_rate"] = val
    return metrics
