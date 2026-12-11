from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Protocol
from zoneinfo import ZoneInfo

from health_cal_sync.models import ActivityRecord, SleepRecord, ensure_utc


class HealthSource(Protocol):
    name: str

    def fetch_activities(self, since: datetime, until: datetime) -> list[ActivityRecord]: ...

    def fetch_sleep(self, since: datetime, until: datetime) -> list[SleepRecord]: ...


def get_zoneinfo(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return ZoneInfo("UTC")


def parse_proto_duration_seconds(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("s"):
        text = text[:-1]
    try:
        return float(text)
    except ValueError:
        return None


def parse_offset_seconds(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("s"):
        try:
            return int(round(float(text[:-1])))
        except ValueError:
            return None
    if text in {"Z", "z"}:
        return 0
    match = re.fullmatch(r"([+-])(\d{2}):?(\d{2})(?::(\d{2}))?", text)
    if match:
        sign = 1 if match.group(1) == "+" else -1
        hours = int(match.group(2))
        minutes = int(match.group(3))
        seconds = int(match.group(4) or 0)
        return sign * (hours * 3600 + minutes * 60 + seconds)
    try:
        return int(round(float(text)))
    except ValueError:
        return None


def apply_utc_offset(dt: datetime, offset_value: Any, fallback_tz: Optional[str] = None) -> datetime:
    utc_dt = ensure_utc(dt)
    offset_sec = parse_offset_seconds(offset_value)
    if offset_sec is not None:
        return utc_dt.astimezone(timezone(timedelta(seconds=offset_sec)))
    if dt.tzinfo is not None and dt.tzinfo != timezone.utc:
        return dt
    if fallback_tz:
        return utc_dt.astimezone(get_zoneinfo(fallback_tz))
    return utc_dt


def parse_rfc3339(value: Any, default_tz: str = "UTC") -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=get_zoneinfo(default_tz))
        return value
    text = str(value or "").strip()
    if not text:
        raise ValueError("Empty timestamp string")
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    frac_match = re.search(r"\.(\d+)(?=[+-]\d{2}:?\d{2}$|$)", text)
    if frac_match:
        digits = frac_match.group(1)
        normalized = (digits + "000000")[:6]
        text = text[: frac_match.start(1)] + normalized + text[frac_match.end(1) :]
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=get_zoneinfo(default_tz))
    return dt


def parse_epoch_value(
    raw: Any,
    zone_offset: Any = None,
    default_tz: str = "UTC",
) -> datetime:
    if isinstance(raw, datetime):
        return apply_utc_offset(raw, zone_offset, fallback_tz=default_tz)
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            raise ValueError("Empty epoch timestamp")
        if re.fullmatch(r"-?\d+(\.\d+)?", stripped):
            num = float(stripped)
        else:
            dt = parse_rfc3339(stripped, default_tz=default_tz)
            return apply_utc_offset(dt, zone_offset, fallback_tz=default_tz)
    elif isinstance(raw, (int, float)):
        num = float(raw)
    else:
        raise ValueError(f"Unsupported timestamp value: {raw!r}")

    abs_num = abs(num)
    if abs_num >= 1e17:
        seconds = num / 1e9
    elif abs_num >= 1e14:
        seconds = num / 1e6
    elif abs_num >= 1e11:
        seconds = num / 1e3
    else:
        seconds = num

    utc_dt = datetime.fromtimestamp(seconds, tz=timezone.utc)
    return apply_utc_offset(utc_dt, zone_offset, fallback_tz=default_tz)


def parse_fitbit_timestamp(raw: str, default_tz: str = "UTC") -> datetime:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("Empty Fitbit timestamp")
    for fmt in ("%m/%d/%y %H:%M:%S", "%m/%d/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            naive = datetime.strptime(text, fmt)
            return naive.replace(tzinfo=get_zoneinfo(default_tz))
        except ValueError:
            continue
    return parse_rfc3339(text, default_tz=default_tz)


def format_rfc3339_utc(dt: datetime) -> str:
    return ensure_utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_civil_datetime(dt: datetime, tz_name: str = "UTC") -> str:
    local_dt = ensure_utc(dt).astimezone(get_zoneinfo(tz_name))
    return local_dt.strftime("%Y-%m-%dT%H:%M:%S")


def safe_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def safe_int(value: Any) -> Optional[int]:
    val = safe_float(value)
    if val is None:
        return None
    return int(round(val))


def within_window(start: datetime, end: datetime, since: datetime, until: datetime) -> bool:
    s_utc = ensure_utc(start)
    e_utc = ensure_utc(end)
    since_utc = ensure_utc(since)
    until_utc = ensure_utc(until)
    return e_utc >= since_utc and s_utc <= until_utc
