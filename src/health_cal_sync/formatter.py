from __future__ import annotations

import hashlib
from typing import Optional

from health_cal_sync.config import SyncConfig
from health_cal_sync.enums import activity_emoji, format_activity_name
from health_cal_sync.models import (
    ActivityRecord,
    CalendarEventSpec,
    CalendarInfo,
    HealthRecord,
    SleepRecord,
    SleepStage,
    SleepStageType,
    ensure_utc,
)

HYPNOGRAM_BAR_MAP: dict[SleepStageType, str] = {
    SleepStageType.DEEP: "▁",
    SleepStageType.LIGHT: "▂",
    SleepStageType.ASLEEP: "▂",
    SleepStageType.REM: "▃",
    SleepStageType.RESTLESS: "▄",
    SleepStageType.AWAKE: "▅",
    SleepStageType.AWAKE_IN_BED: "▅",
    SleepStageType.OUT_OF_BED: "▆",
    SleepStageType.UNKNOWN: "░",
}

PACE_ACTIVITIES: frozenset[str] = frozenset(
    {
        "running",
        "running_treadmill",
        "walking",
        "walking_treadmill",
        "walking_nordic",
        "hiking",
    }
)

SPEED_ACTIVITIES: frozenset[str] = frozenset(
    {
        "biking",
        "biking_mountain",
        "biking_stationary",
        "skiing",
        "snowboarding",
        "skating",
        "rowing",
    }
)


def format_duration_short(seconds: float) -> str:
    total_minutes = max(1, int(round(seconds / 60.0)))
    hours, minutes = divmod(total_minutes, 60)
    if hours > 0 and minutes > 0:
        return f"{hours}h {minutes}m"
    if hours > 0:
        return f"{hours}h"
    return f"{minutes}m"


def format_duration_minutes(minutes: float) -> str:
    return format_duration_short(minutes * 60.0)


def format_distance(meters: float) -> str:
    if meters >= 1000.0:
        return f"{meters / 1000.0:.2f} km"
    return f"{int(round(meters))} m"


def format_pace(seconds: float, meters: float) -> Optional[str]:
    if meters <= 50.0 or seconds <= 0.0:
        return None
    sec_per_km = seconds / (meters / 1000.0)
    if sec_per_km <= 0.0 or sec_per_km > 3600.0:
        return None
    mins, secs = divmod(int(round(sec_per_km)), 60)
    return f"{mins}:{secs:02d} /km"


def format_speed(seconds: float, meters: float) -> Optional[str]:
    if meters <= 50.0 or seconds <= 0.0:
        return None
    kmh = (meters / 1000.0) / (seconds / 3600.0)
    if kmh <= 0.0 or kmh > 150.0:
        return None
    return f"{kmh:.1f} km/h"


def render_hypnogram(stages: list[SleepStage], width: int = 32) -> Optional[str]:
    if not stages:
        return None
    ordered = sorted(stages, key=lambda s: ensure_utc(s.start))
    start_ts = ensure_utc(ordered[0].start).timestamp()
    end_ts = ensure_utc(ordered[-1].end).timestamp()
    span = end_ts - start_ts
    if span <= 0:
        return None

    chars: list[str] = []
    for idx in range(width):
        sample_ts = start_ts + ((idx + 0.5) / width) * span
        bar = "░"
        for stage in ordered:
            s_start = ensure_utc(stage.start).timestamp()
            s_end = ensure_utc(stage.end).timestamp()
            if s_start <= sample_ts <= s_end:
                bar = HYPNOGRAM_BAR_MAP.get(stage.stage, "░")
                break
        chars.append(bar)
    return "".join(chars)


class EventFormatter:
    def __init__(self, sync_config: SyncConfig) -> None:
        self._cfg = sync_config

    def build_spec(self, record: HealthRecord, calendar: CalendarInfo) -> CalendarEventSpec:
        if isinstance(record, ActivityRecord):
            summary, description = self._format_activity(record)
            color_id = self._cfg.activity_color_id
        else:
            summary, description = self._format_sleep(record)
            color_id = self._cfg.sleep_color_id

        content_hash = compute_event_hash(
            calendar_id=calendar.calendar_id,
            summary=summary,
            description=description,
            start_iso=ensure_utc(record.start).isoformat(),
            end_iso=ensure_utc(record.end).isoformat(),
            transparency=self._cfg.event_transparency,
            color_id=color_id,
        )

        return CalendarEventSpec(
            sync_key=record.sync_key,
            content_hash=content_hash,
            source=record.source,
            kind=record.kind,
            calendar_id=calendar.calendar_id,
            calendar_name=calendar.summary,
            summary=summary,
            description=description,
            start=record.start,
            end=record.end,
            transparency=self._cfg.event_transparency,
            color_id=color_id,
            disable_reminders=self._cfg.disable_reminders,
        )

    def _format_activity(self, record: ActivityRecord) -> tuple[str, str]:
        label = format_activity_name(record.activity_type, record.display_name)
        prefix = f"{activity_emoji(record.activity_type)} " if self._cfg.include_emoji else ""
        parts = [f"{prefix}{label}"]
        if record.distance_meters and record.distance_meters >= 50.0:
            parts.append(format_distance(record.distance_meters))
        parts.append(format_duration_short(record.effective_duration_seconds))
        summary = " · ".join(parts)

        lines: list[str] = [
            f"Activity: {label} ({record.activity_type})",
            f"Duration: {format_duration_short(record.duration_seconds)}",
        ]
        if (
            record.active_duration_seconds is not None
            and abs(record.active_duration_seconds - record.duration_seconds) >= 60.0
        ):
            lines.append(f"Active Duration: {format_duration_short(record.active_duration_seconds)}")
        if record.distance_meters and record.distance_meters > 0:
            lines.append(f"Distance: {format_distance(record.distance_meters)}")
            if record.activity_type in PACE_ACTIVITIES:
                pace = format_pace(record.effective_duration_seconds, record.distance_meters)
                if pace:
                    lines.append(f"Avg Pace: {pace}")
            elif record.activity_type in SPEED_ACTIVITIES:
                speed = format_speed(record.effective_duration_seconds, record.distance_meters)
                if speed:
                    lines.append(f"Avg Speed: {speed}")
        if record.calories_kcal and record.calories_kcal > 0:
            lines.append(f"Calories: {int(round(record.calories_kcal))} kcal")
        if record.steps and record.steps > 0:
            lines.append(f"Steps: {record.steps:,}")
        if record.average_heart_rate and record.average_heart_rate > 0:
            lines.append(f"Avg Heart Rate: {int(round(record.average_heart_rate))} bpm")
        if record.elevation_gain_meters and record.elevation_gain_meters > 0:
            lines.append(f"Elevation Gain: {int(round(record.elevation_gain_meters))} m")
        if record.notes:
            lines.append(f"Notes: {record.notes.strip()}")
        if record.origin_app:
            lines.append(f"Origin App: {record.origin_app}")
        lines.append(f"Source: {record.source}")
        lines.append(f"Sync Key: {record.sync_key}")
        return summary, "\n".join(lines)

    def _format_sleep(self, record: SleepRecord) -> tuple[str, str]:
        asleep_min = record.computed_minutes_asleep()
        awake_min = record.computed_minutes_awake()
        in_bed_min = record.duration_seconds / 60.0
        headline_seconds = (asleep_min * 60.0) if (asleep_min and asleep_min > 0) else record.duration_seconds

        if record.is_nap:
            prefix = "💤 " if self._cfg.include_emoji else ""
            label = "Nap"
        else:
            prefix = "😴 " if self._cfg.include_emoji else ""
            label = "Sleep"

        summary = f"{prefix}{label} · {format_duration_short(headline_seconds)}"

        lines: list[str] = [
            f"Time in Bed: {format_duration_minutes(in_bed_min)}",
        ]
        if asleep_min is not None and asleep_min > 0:
            lines.append(f"Time Asleep: {format_duration_minutes(asleep_min)}")
        if awake_min is not None and awake_min > 0:
            lines.append(f"Time Awake: {format_duration_minutes(awake_min)}")

        efficiency = record.efficiency_percent
        if efficiency is None and asleep_min is not None and in_bed_min > 0:
            efficiency = min(100.0, (asleep_min / in_bed_min) * 100.0)
        if efficiency is not None:
            lines.append(f"Efficiency: {int(round(efficiency))}%")

        stage_totals = record.computed_stage_minutes()
        stage_base = sum(stage_totals.values())
        if stage_totals and stage_base > 0:
            ordered_stages = [
                ("deep", "Deep"),
                ("rem", "REM"),
                ("light", "Light"),
                ("asleep", "Asleep"),
                ("awake", "Awake"),
                ("awake_in_bed", "Awake in Bed"),
                ("restless", "Restless"),
                ("out_of_bed", "Out of Bed"),
            ]
            stage_lines: list[str] = []
            for key, title in ordered_stages:
                mins = stage_totals.get(key)
                if mins and mins >= 1.0:
                    pct = int(round((mins / stage_base) * 100.0))
                    stage_lines.append(f"  - {title}: {format_duration_minutes(mins)} ({pct}%)")
            if stage_lines:
                lines.append("Sleep Stages:")
                lines.extend(stage_lines)

        if self._cfg.include_hypnogram and record.stages:
            hypnogram = render_hypnogram(record.stages)
            if hypnogram:
                lines.append(f"Hypnogram (▁Deep ▂Light ▃REM ▅Awake): {hypnogram}")

        if record.notes:
            lines.append(f"Notes: {record.notes.strip()}")
        if record.origin_app:
            lines.append(f"Origin App: {record.origin_app}")
        lines.append(f"Source: {record.source}")
        lines.append(f"Sync Key: {record.sync_key}")
        return summary, "\n".join(lines)


def compute_event_hash(
    calendar_id: str,
    summary: str,
    description: str,
    start_iso: str,
    end_iso: str,
    transparency: str,
    color_id: Optional[str],
) -> str:
    raw = "\n".join(
        [
            calendar_id,
            summary,
            description,
            start_iso,
            end_iso,
            transparency,
            color_id or "",
        ]
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]
