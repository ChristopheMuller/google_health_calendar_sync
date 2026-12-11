from __future__ import annotations

import hmac
import http.server
import json
import threading
from typing import Any, Callable, Optional

from health_cal_sync.auth import StaticTokenProvider
from health_cal_sync.config import GoogleHealthApiConfig
from health_cal_sync.enums import (
    format_activity_name,
    normalize_activity_type,
    normalize_sleep_stage,
)
from health_cal_sync.models import ActivityRecord, HealthRecord, SleepRecord, SleepStage, SyncStats
from health_cal_sync.sources.base import (
    apply_utc_offset,
    parse_epoch_value,
    safe_float,
    safe_int,
)
from health_cal_sync.sources.google_health_api import GoogleHealthApiSource

MAX_PAYLOAD_BYTES = 10 * 1024 * 1024


def parse_webhook_payload(
    payload: Any,
    default_timezone: str = "UTC",
    source_name: str = "webhook",
) -> list[HealthRecord]:
    records: list[HealthRecord] = []
    if isinstance(payload, list):
        for item in payload:
            records.extend(parse_webhook_payload(item, default_timezone, source_name))
        return records

    if not isinstance(payload, dict):
        return records

    raw_points = payload.get("dataPoints") or payload.get("reconciledDataPoints")
    if isinstance(raw_points, list):
        gha = GoogleHealthApiSource(
            token_provider=StaticTokenProvider(""),
            config=GoogleHealthApiConfig(),
            default_timezone=default_timezone,
        )
        for point in raw_points:
            if not isinstance(point, dict):
                continue
            if "exercise" in point:
                rec = gha._parse_exercise_point(point)
                if rec is not None:
                    rec.source = source_name
                    records.append(rec)
            elif "sleep" in point:
                rec = gha._parse_sleep_point(point)
                if rec is not None:
                    rec.source = source_name
                    records.append(rec)
        if records:
            return records

    if "data" in payload and isinstance(payload["data"], (dict, list)):
        nested = payload["data"]
        if isinstance(nested, dict):
            for key in ("exercises", "exercise", "exerciseSessions", "activities", "workouts"):
                if isinstance(nested.get(key), list):
                    for item in nested[key]:
                        rec = _parse_activity_dict(item, default_timezone, source_name)
                        if rec is not None:
                            records.append(rec)
            for key in ("sleep", "sleeps", "sleepSessions"):
                if isinstance(nested.get(key), list):
                    for item in nested[key]:
                        rec = _parse_sleep_dict(item, default_timezone, source_name)
                        if rec is not None:
                            records.append(rec)
        else:
            records.extend(parse_webhook_payload(nested, default_timezone, source_name))
        if records:
            return records

    for key in ("records", "items", "events"):
        if isinstance(payload.get(key), list):
            for item in payload[key]:
                records.extend(parse_webhook_payload(item, default_timezone, source_name))
            return records

    for key in ("exercises", "exerciseSessions", "activities", "workouts"):
        if isinstance(payload.get(key), list):
            for item in payload[key]:
                rec = _parse_activity_dict(item, default_timezone, source_name)
                if rec is not None:
                    records.append(rec)
    for key in ("sleep", "sleeps", "sleepSessions"):
        if isinstance(payload.get(key), list):
            for item in payload[key]:
                rec = _parse_sleep_dict(item, default_timezone, source_name)
                if rec is not None:
                    records.append(rec)
    if records:
        return records

    kind_hint = str(payload.get("kind") or payload.get("recordType") or payload.get("type") or "").lower()
    if "sleep" in kind_hint or "stages" in payload or "minutesAsleep" in payload:
        rec = _parse_sleep_dict(payload, default_timezone, source_name)
        if rec is not None:
            records.append(rec)
        return records

    if (
        "activity" in kind_hint
        or "exercise" in kind_hint
        or "workout" in kind_hint
        or "exerciseType" in payload
        or "exercise_type" in payload
        or "activityType" in payload
        or "activity_type" in payload
    ):
        rec = _parse_activity_dict(payload, default_timezone, source_name)
        if rec is not None:
            records.append(rec)
        return records

    return records


def _parse_activity_dict(
    item: Any,
    default_tz: str,
    source_name: str,
) -> Optional[ActivityRecord]:
    if not isinstance(item, dict):
        return None
    raw_start = item.get("startTime") or item.get("start_time") or item.get("start")
    raw_end = item.get("endTime") or item.get("end_time") or item.get("end")
    if raw_start is None or raw_end is None:
        return None
    start_off = item.get("startZoneOffset") or item.get("start_zone_offset") or item.get("startUtcOffset")
    end_off = item.get("endZoneOffset") or item.get("end_zone_offset") or item.get("endUtcOffset") or start_off
    start = apply_utc_offset(parse_epoch_value(raw_start, default_tz=default_tz), start_off, fallback_tz=default_tz)
    end = apply_utc_offset(parse_epoch_value(raw_end, default_tz=default_tz), end_off, fallback_tz=default_tz)
    if end <= start:
        return None

    raw_type = (
        item.get("exerciseType")
        if item.get("exerciseType") is not None
        else item.get("exercise_type")
        if item.get("exercise_type") is not None
        else item.get("activityType")
        if item.get("activityType") is not None
        else item.get("activity_type")
        or "workout"
    )
    if isinstance(raw_type, str) and raw_type.isdigit():
        raw_type = int(raw_type)
    slug = normalize_activity_type(raw_type)
    custom_name = item.get("title") or item.get("displayName") or item.get("name")
    display_name = format_activity_name(slug, str(custom_name) if custom_name else None)
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    ext_id = str(item.get("id") or item.get("uuid") or metadata.get("id") or "")
    origin_app = (
        item.get("originApp")
        or item.get("origin_app")
        or metadata.get("dataOrigin")
        or (metadata.get("dataOrigin", {}).get("packageName") if isinstance(metadata.get("dataOrigin"), dict) else None)
    )
    if isinstance(origin_app, dict):
        origin_app = origin_app.get("packageName")

    return ActivityRecord(
        source=source_name,
        external_id=ext_id,
        activity_type=slug,
        display_name=display_name,
        start=start,
        end=end,
        distance_meters=safe_float(item.get("distanceMeters") or item.get("distance_meters") or item.get("distance")),
        calories_kcal=safe_float(item.get("caloriesKcal") or item.get("calories_kcal") or item.get("calories")),
        steps=safe_int(item.get("steps")),
        average_heart_rate=safe_float(item.get("averageHeartRate") or item.get("average_heart_rate")),
        elevation_gain_meters=safe_float(item.get("elevationGainMeters") or item.get("elevation_gain_meters")),
        notes=item.get("notes"),
        origin_app=str(origin_app) if origin_app else None,
    )


def _parse_sleep_dict(
    item: Any,
    default_tz: str,
    source_name: str,
) -> Optional[SleepRecord]:
    if not isinstance(item, dict):
        return None
    raw_start = item.get("startTime") or item.get("start_time") or item.get("start")
    raw_end = item.get("endTime") or item.get("end_time") or item.get("end")
    if raw_start is None or raw_end is None:
        return None
    start_off = item.get("startZoneOffset") or item.get("start_zone_offset") or item.get("startUtcOffset")
    end_off = item.get("endZoneOffset") or item.get("end_zone_offset") or item.get("endUtcOffset") or start_off
    start = apply_utc_offset(parse_epoch_value(raw_start, default_tz=default_tz), start_off, fallback_tz=default_tz)
    end = apply_utc_offset(parse_epoch_value(raw_end, default_tz=default_tz), end_off, fallback_tz=default_tz)
    if end <= start:
        return None

    stages: list[SleepStage] = []
    for st in item.get("stages") or []:
        if not isinstance(st, dict):
            continue
        s_start_raw = st.get("startTime") or st.get("start_time") or st.get("start")
        s_end_raw = st.get("endTime") or st.get("end_time") or st.get("end")
        if s_start_raw is None or s_end_raw is None:
            continue
        s_start = apply_utc_offset(
            parse_epoch_value(s_start_raw, default_tz=default_tz),
            start_off,
            fallback_tz=default_tz,
        )
        s_end = apply_utc_offset(
            parse_epoch_value(s_end_raw, default_tz=default_tz),
            end_off,
            fallback_tz=default_tz,
        )
        if s_end <= s_start:
            continue
        raw_stage = st.get("stage") if st.get("stage") is not None else st.get("type")
        if isinstance(raw_stage, str) and raw_stage.isdigit():
            raw_stage = int(raw_stage)
        stages.append(SleepStage(stage=normalize_sleep_stage(raw_stage), start=s_start, end=s_end))

    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    ext_id = str(item.get("id") or item.get("uuid") or metadata.get("id") or "")
    origin_app = item.get("originApp") or item.get("origin_app") or metadata.get("dataOrigin")
    if isinstance(origin_app, dict):
        origin_app = origin_app.get("packageName")

    raw_main = item.get("isMainSleep") if "isMainSleep" in item else item.get("mainSleep")
    return SleepRecord(
        source=source_name,
        external_id=ext_id,
        start=start,
        end=end,
        is_main_sleep=bool(raw_main) if raw_main is not None else None,
        minutes_asleep=safe_float(item.get("minutesAsleep") or item.get("minutes_asleep")),
        minutes_awake=safe_float(item.get("minutesAwake") or item.get("minutes_awake")),
        efficiency_percent=safe_float(item.get("efficiency") or item.get("efficiency_percent")),
        stages=stages,
        notes=item.get("notes") or item.get("title"),
        origin_app=str(origin_app) if origin_app else None,
    )


class WebhookServer:
    def __init__(
        self,
        host: str,
        port: int,
        sync_callback: Callable[[list[HealthRecord]], SyncStats],
        default_timezone: str = "UTC",
        secret: Optional[str] = None,
    ) -> None:
        self._host = host
        self._port = port
        self._sync_callback = sync_callback
        self._default_tz = default_timezone
        self._secret = secret
        self._lock = threading.Lock()
        self._httpd: Optional[http.server.ThreadingHTTPServer] = None

    @property
    def server_address(self) -> tuple[str, int]:
        if self._httpd is None:
            return (self._host, self._port)
        addr = self._httpd.server_address
        return (str(addr[0]), int(addr[1]))

    def handle_request(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        raw_body: bytes = b"",
    ) -> tuple[int, dict[str, Any]]:
        clean_path = path.rstrip("/")
        if method.upper() == "GET":
            if clean_path == "/healthz":
                return 200, {"status": "ok"}
            return 404, {"error": "not_found"}

        if method.upper() != "POST":
            return 405, {"error": "method_not_allowed"}

        if clean_path not in {"/webhook", "/webhook/health-connect", "/webhook/records"}:
            return 404, {"error": "not_found"}

        if not self._is_authorized(headers):
            return 401, {"error": "unauthorized"}

        if len(raw_body) == 0 or len(raw_body) > MAX_PAYLOAD_BYTES:
            return 400, {"error": "invalid_content_length"}

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception:
            return 400, {"error": "invalid_json"}

        records = parse_webhook_payload(payload, default_timezone=self._default_tz)
        if not records:
            return 200, {"accepted": 0, "stats": SyncStats().to_dict()}

        try:
            with self._lock:
                stats = self._sync_callback(records)
        except Exception as exc:
            return 500, {"error": str(exc)}

        return 200, {"accepted": len(records), "stats": stats.to_dict()}

    def make_handler_class(self) -> type[http.server.BaseHTTPRequestHandler]:
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                status, body = parent.handle_request("GET", self.path, dict(self.headers.items()))
                self._send_json(status, body)

            def do_POST(self) -> None:
                content_length = safe_int(self.headers.get("Content-Length")) or 0
                if content_length <= 0 or content_length > MAX_PAYLOAD_BYTES:
                    self._send_json(400, {"error": "invalid_content_length"})
                    return
                raw_body = self.rfile.read(content_length)
                status, body = parent.handle_request(
                    "POST",
                    self.path,
                    dict(self.headers.items()),
                    raw_body,
                )
                self._send_json(status, body)

            def _send_json(self, status: int, body: dict[str, Any]) -> None:
                encoded = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format: str, *args: Any) -> None:
                return

        return Handler

    def build_server(self) -> http.server.ThreadingHTTPServer:
        self._httpd = http.server.ThreadingHTTPServer((self._host, self._port), self.make_handler_class())
        return self._httpd

    def serve_forever(self) -> None:
        server = self._httpd or self.build_server()
        try:
            server.serve_forever()
        finally:
            server.server_close()

    def shutdown(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()

    def _is_authorized(self, headers: Any) -> bool:
        if not self._secret:
            return True
        lowered = {str(k).lower(): str(v) for k, v in headers.items()}
        auth_header = lowered.get("authorization", "")
        if auth_header.startswith("Bearer "):
            candidate = auth_header[7:].strip()
            if hmac.compare_digest(candidate, self._secret):
                return True
        api_key = lowered.get("x-api-key", "").strip()
        if api_key and hmac.compare_digest(api_key, self._secret):
            return True
        return False
