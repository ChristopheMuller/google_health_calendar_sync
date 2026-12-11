from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional

from health_cal_sync.auth import TokenProvider
from health_cal_sync.config import GoogleHealthApiConfig
from health_cal_sync.enums import format_activity_name, normalize_activity_type, normalize_sleep_stage
from health_cal_sync.http_client import ApiError, HttpClient
from health_cal_sync.models import ActivityRecord, SleepRecord, SleepStage
from health_cal_sync.sources.base import (
    apply_utc_offset,
    format_civil_datetime,
    format_rfc3339_utc,
    parse_proto_duration_seconds,
    parse_rfc3339,
    safe_float,
    safe_int,
    within_window,
)


class GoogleHealthApiSource:
    name = "google_health_api"

    def __init__(
        self,
        token_provider: TokenProvider,
        config: GoogleHealthApiConfig,
        default_timezone: str = "UTC",
        http_client: Optional[HttpClient] = None,
    ) -> None:
        self._tokens = token_provider
        self._cfg = config
        self._default_tz = default_timezone
        self._http = http_client or HttpClient()

    def get_identity(self) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._tokens.get_access_token()}"}
        try:
            payload = self._http.request_json(
                "GET",
                f"{self._cfg.base_url}/users/me/identity",
                headers=headers,
            )
            return dict(payload) if isinstance(payload, dict) else {}
        except ApiError as exc:
            if "DISALLOWED_OAUTH_SCOPES" in exc.body_text or "disallowed OAuth scope" in str(exc):
                raise ApiError(
                    status_code=exc.status_code,
                    message=(
                        "Google Health API rejected the OAuth token because it contains non-health "
                        "scopes (e.g. Calendar or Drive). Run "
                        "'PYTHONPATH=src python3 -m health_cal_sync auth login --target health' "
                        "to mint an isolated Google Health token."
                    ),
                    url=exc.url,
                    body_text=exc.body_text,
                ) from exc
            if "ACCOUNT_NOT_LINKED" in exc.body_text or "ACCOUNT_NOT_LINKED" in str(exc):
                raise ApiError(
                    status_code=exc.status_code,
                    message=(
                        "Google Account is not linked to a Google Health profile (ACCOUNT_NOT_LINKED). "
                        "Open the Google Health mobile app, sign in with your Google Account to create "
                        "or migrate your Fitbit profile, then retry."
                    ),
                    url=exc.url,
                    body_text=exc.body_text,
                ) from exc
            raise

    def fetch_activities(self, since: datetime, until: datetime) -> list[ActivityRecord]:
        since_civil = format_civil_datetime(since - timedelta(hours=12), self._default_tz)
        until_civil = format_civil_datetime(until + timedelta(hours=14), self._default_tz)
        filter_expr = (
            f'exercise.interval.civil_start_time >= "{since_civil}" '
            f'AND exercise.interval.civil_start_time < "{until_civil}"'
        )
        raw_points = self._fetch_data_points("exercise", filter_expr)
        records: list[ActivityRecord] = []
        for point in raw_points:
            parsed = self._parse_exercise_point(point)
            if parsed is not None and within_window(parsed.start, parsed.end, since, until):
                records.append(parsed)
        return records

    def fetch_sleep(self, since: datetime, until: datetime) -> list[SleepRecord]:
        filter_expr = (
            f'sleep.interval.end_time >= "{format_rfc3339_utc(since)}" '
            f'AND sleep.interval.end_time < "{format_rfc3339_utc(until)}"'
        )
        raw_points = self._fetch_data_points("sleep", filter_expr)
        records: list[SleepRecord] = []
        for point in raw_points:
            parsed = self._parse_sleep_point(point)
            if parsed is not None:
                records.append(parsed)
        return records

    def _fetch_data_points(self, data_type: str, filter_expr: str) -> list[dict[str, Any]]:
        if self._cfg.use_reconcile:
            try:
                return self._paginate(
                    endpoint=f"{self._cfg.base_url}/users/me/dataTypes/{data_type}/dataPoints:reconcile",
                    filter_expr=filter_expr,
                    include_source_family=True,
                )
            except ApiError as exc:
                if exc.status_code not in {404, 405, 501}:
                    raise
        return self._paginate(
            endpoint=f"{self._cfg.base_url}/users/me/dataTypes/{data_type}/dataPoints",
            filter_expr=filter_expr,
            include_source_family=False,
        )

    def _paginate(
        self,
        endpoint: str,
        filter_expr: str,
        include_source_family: bool,
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        page_token: Optional[str] = None
        seen_tokens: set[str] = set()
        page_size = min(25, max(1, self._cfg.page_size))

        while True:
            params: dict[str, Any] = {
                "filter": filter_expr,
                "pageSize": page_size,
            }
            if include_source_family and self._cfg.data_source_family:
                params["dataSourceFamily"] = _normalize_data_source_family(
                    self._cfg.data_source_family
                )
            if page_token:
                params["pageToken"] = page_token

            headers = {"Authorization": f"Bearer {self._tokens.get_access_token()}"}
            payload = self._http.request_json("GET", endpoint, headers=headers, params=params)
            points = payload.get("dataPoints") or payload.get("reconciledDataPoints") or []
            if isinstance(points, list):
                for item in points:
                    if isinstance(item, dict):
                        collected.append(item)

            next_token = payload.get("nextPageToken")
            if not next_token or next_token in seen_tokens:
                break
            seen_tokens.add(str(next_token))
            page_token = str(next_token)

        return collected

    def _parse_exercise_point(self, point: dict[str, Any]) -> Optional[ActivityRecord]:
        exercise = point.get("exercise")
        if not isinstance(exercise, dict):
            return None
        interval = exercise.get("interval") or point.get("interval")
        if not isinstance(interval, dict):
            return None

        start_raw = interval.get("startTime") or interval.get("civilStartTime")
        end_raw = interval.get("endTime") or interval.get("civilEndTime")
        if not start_raw or not end_raw:
            return None

        start = apply_utc_offset(
            parse_rfc3339(start_raw, default_tz=self._default_tz),
            interval.get("startUtcOffset"),
            fallback_tz=self._default_tz,
        )
        end = apply_utc_offset(
            parse_rfc3339(end_raw, default_tz=self._default_tz),
            interval.get("endUtcOffset") or interval.get("startUtcOffset"),
            fallback_tz=self._default_tz,
        )
        if end <= start:
            return None

        raw_type = exercise.get("exerciseType") or exercise.get("activityType") or "OTHER"
        activity_slug = normalize_activity_type(raw_type)
        display_name = format_activity_name(activity_slug, exercise.get("displayName"))

        metrics = exercise.get("metricsSummary") or {}
        stats = exercise.get("stats") or {}

        distance_m = _extract_distance_meters(metrics, stats)
        calories = _extract_calories_kcal(metrics, stats)
        steps = safe_int(metrics.get("steps") or _stat_value(stats, "steps"))
        avg_hr = safe_float(
            metrics.get("averageHeartRateBeatsPerMinute")
            or metrics.get("averageHeartRate")
            or _stat_value(stats, "averageHeartRate")
        )
        elev_mm = safe_float(metrics.get("elevationGainMillimeters"))
        elev_m = (elev_mm / 1000.0) if elev_mm is not None else safe_float(metrics.get("elevationGainMeters"))
        active_dur = parse_proto_duration_seconds(exercise.get("activeDuration"))

        data_source = point.get("dataSource") or {}
        origin_app = (
            data_source.get("applicationId")
            or data_source.get("sourceId")
            or data_source.get("platform")
        )
        recording_method = data_source.get("recordingMethod")
        external_id = str(point.get("dataPointName") or point.get("name") or "")

        return ActivityRecord(
            source=self.name,
            external_id=external_id,
            activity_type=activity_slug,
            display_name=display_name,
            start=start,
            end=end,
            active_duration_seconds=active_dur,
            distance_meters=distance_m,
            calories_kcal=calories,
            steps=steps,
            average_heart_rate=avg_hr,
            elevation_gain_meters=elev_m,
            notes=exercise.get("notes"),
            origin_app=str(origin_app) if origin_app else None,
            recording_method=str(recording_method) if recording_method else None,
        )

    def _parse_sleep_point(self, point: dict[str, Any]) -> Optional[SleepRecord]:
        sleep = point.get("sleep")
        if not isinstance(sleep, dict):
            return None
        interval = sleep.get("interval") or point.get("interval")
        if not isinstance(interval, dict):
            return None

        start_raw = interval.get("startTime") or interval.get("civilStartTime")
        end_raw = interval.get("endTime") or interval.get("civilEndTime")
        if not start_raw or not end_raw:
            return None

        start = apply_utc_offset(
            parse_rfc3339(start_raw, default_tz=self._default_tz),
            interval.get("startUtcOffset"),
            fallback_tz=self._default_tz,
        )
        end = apply_utc_offset(
            parse_rfc3339(end_raw, default_tz=self._default_tz),
            interval.get("endUtcOffset") or interval.get("startUtcOffset"),
            fallback_tz=self._default_tz,
        )
        if end <= start:
            return None

        metadata = sleep.get("metadata") or {}
        summary = sleep.get("summary") or {}
        raw_main = metadata.get("mainSleep")
        raw_nap = metadata.get("nap")
        if raw_nap is True:
            is_main: Optional[bool] = False
        elif raw_main is not None:
            is_main = bool(raw_main)
        else:
            is_main = None

        stage_minutes: dict[str, float] = {}
        stages_summary = summary.get("stagesSummary") or []
        if isinstance(stages_summary, list):
            for entry in stages_summary:
                if not isinstance(entry, dict):
                    continue
                stage_enum = normalize_sleep_stage(entry.get("type") or entry.get("stage"))
                mins = safe_float(entry.get("minutes"))
                if mins is not None and mins > 0:
                    stage_minutes[stage_enum.value] = stage_minutes.get(stage_enum.value, 0.0) + mins

        stages: list[SleepStage] = []
        raw_stages = sleep.get("stages") or []
        if isinstance(raw_stages, list):
            for entry in raw_stages:
                if not isinstance(entry, dict):
                    continue
                stage_enum = normalize_sleep_stage(entry.get("type") or entry.get("stage"))
                s_interval = entry.get("interval") if isinstance(entry.get("interval"), dict) else entry
                s_start_raw = s_interval.get("startTime")
                s_end_raw = s_interval.get("endTime")
                if s_start_raw and s_end_raw:
                    s_start = apply_utc_offset(
                        parse_rfc3339(s_start_raw, default_tz=self._default_tz),
                        s_interval.get("startUtcOffset") or interval.get("startUtcOffset"),
                        fallback_tz=self._default_tz,
                    )
                    s_end = apply_utc_offset(
                        parse_rfc3339(s_end_raw, default_tz=self._default_tz),
                        s_interval.get("endUtcOffset") or interval.get("endUtcOffset"),
                        fallback_tz=self._default_tz,
                    )
                    if s_end > s_start:
                        stages.append(SleepStage(stage=stage_enum, start=s_start, end=s_end))
                elif entry.get("durationSeconds") is not None:
                    dur_sec = safe_float(entry.get("durationSeconds"))
                    if dur_sec and dur_sec > 0:
                        key = stage_enum.value
                        stage_minutes[key] = stage_minutes.get(key, 0.0) + (dur_sec / 60.0)

        data_source = point.get("dataSource") or {}
        origin_app = (
            data_source.get("applicationId")
            or data_source.get("sourceId")
            or data_source.get("platform")
        )
        external_id = str(point.get("dataPointName") or point.get("name") or "")

        return SleepRecord(
            source=self.name,
            external_id=external_id,
            start=start,
            end=end,
            is_main_sleep=is_main,
            sleep_type=str(sleep.get("type")) if sleep.get("type") else None,
            minutes_asleep=safe_float(summary.get("minutesAsleep")),
            minutes_awake=safe_float(summary.get("minutesAwake")),
            minutes_to_fall_asleep=safe_float(summary.get("minutesToFallAsleep")),
            minutes_after_wakeup=safe_float(summary.get("minutesAfterWakeUp")),
            stage_minutes=stage_minutes,
            stages=stages,
            origin_app=str(origin_app) if origin_app else None,
        )


def _normalize_data_source_family(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return cleaned
    if cleaned.startswith("users/"):
        return cleaned
    return f"users/me/dataSourceFamilies/{cleaned}"


def _stat_value(stats: dict[str, Any], key: str) -> Any:
    entry = stats.get(key)
    if isinstance(entry, dict):
        return entry.get("value")
    return entry


def _extract_distance_meters(metrics: dict[str, Any], stats: dict[str, Any]) -> Optional[float]:
    dist_mm = safe_float(metrics.get("distanceMillimeters"))
    if dist_mm is not None:
        return dist_mm / 1000.0
    dist_m = safe_float(metrics.get("distanceMeters"))
    if dist_m is not None:
        return dist_m
    stat_dist = stats.get("distance")
    if isinstance(stat_dist, dict):
        val = safe_float(stat_dist.get("value"))
        unit = str(stat_dist.get("unit", "METERS")).upper()
        if val is None:
            return None
        if "KILOMETER" in unit:
            return val * 1000.0
        if "MILE" in unit:
            return val * 1609.344
        if "MILLIMETER" in unit:
            return val / 1000.0
        return val
    return safe_float(stat_dist)


def _extract_calories_kcal(metrics: dict[str, Any], stats: dict[str, Any]) -> Optional[float]:
    kcal = safe_float(metrics.get("caloriesKcal") or metrics.get("activeCaloriesKcal"))
    if kcal is not None:
        return kcal
    stat_cal = _stat_value(stats, "totalCaloriesBurned") or _stat_value(stats, "calories")
    return safe_float(stat_cal)
