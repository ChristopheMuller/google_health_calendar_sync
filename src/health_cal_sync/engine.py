from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from health_cal_sync.config import AppConfig
from health_cal_sync.formatter import EventFormatter
from health_cal_sync.http_client import ApiError
from health_cal_sync.models import (
    ActivityRecord,
    CalendarEventSpec,
    CalendarInfo,
    HealthRecord,
    RecordKind,
    RemoteCalendarEvent,
    SleepRecord,
    SyncActionItem,
    SyncActionType,
    SyncStats,
    ensure_utc,
)
from health_cal_sync.router import CalendarRouter
from health_cal_sync.sinks.base import CalendarSink
from health_cal_sync.sources.base import HealthSource
from health_cal_sync.state import StateStore


def overlap_ratio(
    start_a: datetime,
    end_a: datetime,
    start_b: datetime,
    end_b: datetime,
) -> float:
    sa = ensure_utc(start_a).timestamp()
    ea = ensure_utc(end_a).timestamp()
    sb = ensure_utc(start_b).timestamp()
    eb = ensure_utc(end_b).timestamp()
    dur_a = max(0.0, ea - sa)
    dur_b = max(0.0, eb - sb)
    if dur_a <= 0.0 or dur_b <= 0.0:
        return 0.0
    inter = max(0.0, min(ea, eb) - max(sa, sb))
    return inter / min(dur_a, dur_b)


def _record_richness_score(record: HealthRecord) -> int:
    if isinstance(record, ActivityRecord):
        score = 0
        for field_val in (
            record.distance_meters,
            record.calories_kcal,
            record.steps,
            record.average_heart_rate,
            record.elevation_gain_meters,
            record.notes,
        ):
            if field_val is not None:
                score += 1
        return score
    score = len(record.stages) + len(record.stage_minutes)
    for field_val in (record.minutes_asleep, record.efficiency_percent, record.notes):
        if field_val is not None:
            score += 2
    return score


def deduplicate_records(
    records: list[HealthRecord],
    tolerance_seconds: int = 120,
) -> tuple[list[HealthRecord], int]:
    ordered = sorted(records, key=lambda r: (r.kind.value, ensure_utc(r.start), ensure_utc(r.end)))
    kept: list[HealthRecord] = []
    removed = 0

    for candidate in ordered:
        duplicate_idx: Optional[int] = None
        for idx in range(len(kept) - 1, -1, -1):
            prev = kept[idx]
            if prev.kind != candidate.kind:
                continue
            if prev.sync_key == candidate.sync_key:
                duplicate_idx = idx
                break
            start_diff = abs((ensure_utc(prev.start) - ensure_utc(candidate.start)).total_seconds())
            end_diff = abs((ensure_utc(prev.end) - ensure_utc(candidate.end)).total_seconds())
            if start_diff <= tolerance_seconds and end_diff <= tolerance_seconds:
                if (
                    isinstance(prev, ActivityRecord)
                    and isinstance(candidate, ActivityRecord)
                    and prev.activity_type != candidate.activity_type
                ):
                    continue
                duplicate_idx = idx
                break

        if duplicate_idx is None:
            kept.append(candidate)
        else:
            removed += 1
            if _record_richness_score(candidate) > _record_richness_score(kept[duplicate_idx]):
                kept[duplicate_idx] = candidate

    return kept, removed


class SyncEngine:
    def __init__(
        self,
        config: AppConfig,
        sink: CalendarSink,
        state_store: StateStore,
    ) -> None:
        self._cfg = config
        self._sink = sink
        self._state = state_store
        self._formatter = EventFormatter(config.sync)
        self._router = CalendarRouter(config.calendars, config.timezone, sink)

    @property
    def router(self) -> CalendarRouter:
        return self._router

    def sync_source(
        self,
        source: HealthSource,
        since: datetime,
        until: datetime,
        dry_run: bool = False,
        include_activities: bool = True,
        include_sleep: bool = True,
    ) -> SyncStats:
        started_at = datetime.now(timezone.utc)
        records: list[HealthRecord] = []
        fetched_activities = 0
        fetched_sleep = 0

        if include_activities:
            activities = source.fetch_activities(since, until)
            fetched_activities = len(activities)
            records.extend(activities)
        if include_sleep:
            sleeps = source.fetch_sleep(since, until)
            fetched_sleep = len(sleeps)
            records.extend(sleeps)

        stats = self.sync_records(records, dry_run=dry_run)
        stats.fetched_activities = fetched_activities
        stats.fetched_sleep = fetched_sleep

        finished_at = datetime.now(timezone.utc)
        self._state.record_run(
            started_at=started_at,
            finished_at=finished_at,
            provider=source.name,
            dry_run=dry_run,
            stats=stats,
        )
        return stats

    def sync_records(
        self,
        records: list[HealthRecord],
        dry_run: bool = False,
    ) -> SyncStats:
        stats = SyncStats()
        stats.fetched_activities = sum(1 for r in records if isinstance(r, ActivityRecord))
        stats.fetched_sleep = sum(1 for r in records if isinstance(r, SleepRecord))

        deduped, removed = deduplicate_records(records, self._cfg.sync.dedup_tolerance_seconds)
        stats.deduplicated = removed

        eligible: list[HealthRecord] = []
        for record in deduped:
            reason = self._filter_reason(record)
            if reason is not None:
                stats.record_action(
                    SyncActionItem(
                        action=SyncActionType.SKIPPED_FILTERED,
                        sync_key=record.sync_key,
                        kind=record.kind,
                        summary=self._quick_label(record),
                        calendar_name=self._router.target_identifier(record),
                        start=record.start.isoformat(),
                        end=record.end.isoformat(),
                        detail=reason,
                    )
                )
                continue
            eligible.append(record)

        if not eligible:
            return stats

        specs_by_calendar: dict[str, list[CalendarEventSpec]] = {}
        for record in eligible:
            if dry_run and self._cfg.calendars.auto_create_missing:
                try:
                    cal_info = self._router.resolve_for_record(record, allow_create=False)
                except LookupError:
                    target = self._router.target_identifier(record)
                    cal_info = CalendarInfo(
                        calendar_id=f"dry-run:{target}",
                        summary=target,
                        time_zone=self._cfg.timezone,
                    )
            else:
                cal_info = self._router.resolve_for_record(
                    record,
                    allow_create=not dry_run and self._cfg.calendars.auto_create_missing,
                )
            spec = self._formatter.build_spec(record, cal_info)
            specs_by_calendar.setdefault(cal_info.calendar_id, []).append(spec)

        for calendar_id, specs in specs_by_calendar.items():
            if calendar_id.startswith("dry-run:"):
                remote_events: list[RemoteCalendarEvent] = []
            else:
                remote_events = self._fetch_remote_window(calendar_id, specs)
            by_sync_key: dict[str, RemoteCalendarEvent] = {
                ev.sync_key: ev for ev in remote_events if ev.sync_key
            }
            use_key_lookup = (not calendar_id.startswith("dry-run:")) and len(specs) <= 20
            for spec in specs:
                self._process_spec(spec, by_sync_key, remote_events, dry_run, stats, use_key_lookup)

        return stats

    def _fetch_remote_window(
        self,
        calendar_id: str,
        specs: list[CalendarEventSpec],
    ) -> list[RemoteCalendarEvent]:
        min_start = min(ensure_utc(s.start) for s in specs) - timedelta(hours=12)
        max_end = max(ensure_utc(s.end) for s in specs) + timedelta(hours=12)
        return self._sink.list_events(calendar_id, min_start, max_end)

    def _process_spec(
        self,
        spec: CalendarEventSpec,
        remote_by_key: dict[str, RemoteCalendarEvent],
        remote_events: list[RemoteCalendarEvent],
        dry_run: bool,
        stats: SyncStats,
        use_key_lookup: bool = True,
    ) -> None:
        local_state = self._state.get_event(spec.sync_key)
        remote_match = remote_by_key.get(spec.sync_key)
        if remote_match is None and local_state is None and use_key_lookup:
            remote_match = self._sink.find_event_by_sync_key(spec.calendar_id, spec.sync_key)

        if remote_match is not None:
            remote_unchanged = (
                (remote_match.content_hash and remote_match.content_hash == spec.content_hash)
                or (
                    local_state is not None
                    and local_state.event_id == remote_match.event_id
                    and local_state.content_hash == spec.content_hash
                )
            )
            if remote_unchanged:
                if not dry_run:
                    self._save_state(spec, remote_match.event_id)
                stats.record_action(
                    SyncActionItem(
                        action=SyncActionType.SKIPPED_UNCHANGED,
                        sync_key=spec.sync_key,
                        kind=spec.kind,
                        summary=spec.summary,
                        calendar_name=spec.calendar_name,
                        start=spec.start.isoformat(),
                        end=spec.end.isoformat(),
                        event_id=remote_match.event_id,
                    )
                )
                return

            if dry_run:
                stats.record_action(
                    SyncActionItem(
                        action=SyncActionType.WOULD_UPDATE,
                        sync_key=spec.sync_key,
                        kind=spec.kind,
                        summary=spec.summary,
                        calendar_name=spec.calendar_name,
                        start=spec.start.isoformat(),
                        end=spec.end.isoformat(),
                        event_id=remote_match.event_id,
                    )
                )
                return

            updated = self._sink.update_event(remote_match.event_id, spec)
            self._save_state(spec, updated.event_id)
            stats.record_action(
                SyncActionItem(
                    action=SyncActionType.UPDATED,
                    sync_key=spec.sync_key,
                    kind=spec.kind,
                    summary=spec.summary,
                    calendar_name=spec.calendar_name,
                    start=spec.start.isoformat(),
                    end=spec.end.isoformat(),
                    event_id=updated.event_id,
                )
            )
            return

        if local_state is not None and local_state.calendar_id == spec.calendar_id:
            if local_state.content_hash == spec.content_hash:
                stats.record_action(
                    SyncActionItem(
                        action=SyncActionType.SKIPPED_UNCHANGED,
                        sync_key=spec.sync_key,
                        kind=spec.kind,
                        summary=spec.summary,
                        calendar_name=spec.calendar_name,
                        start=spec.start.isoformat(),
                        end=spec.end.isoformat(),
                        event_id=local_state.event_id,
                    )
                )
                return
            if dry_run:
                stats.record_action(
                    SyncActionItem(
                        action=SyncActionType.WOULD_UPDATE,
                        sync_key=spec.sync_key,
                        kind=spec.kind,
                        summary=spec.summary,
                        calendar_name=spec.calendar_name,
                        start=spec.start.isoformat(),
                        end=spec.end.isoformat(),
                        event_id=local_state.event_id,
                    )
                )
                return
            try:
                updated = self._sink.update_event(local_state.event_id, spec)
                self._save_state(spec, updated.event_id)
                stats.record_action(
                    SyncActionItem(
                        action=SyncActionType.UPDATED,
                        sync_key=spec.sync_key,
                        kind=spec.kind,
                        summary=spec.summary,
                        calendar_name=spec.calendar_name,
                        start=spec.start.isoformat(),
                        end=spec.end.isoformat(),
                        event_id=updated.event_id,
                    )
                )
                return
            except ApiError as exc:
                if exc.status_code not in {404, 410}:
                    raise

        if self._cfg.sync.skip_existing_overlaps:
            overlap_ev = self._find_overlapping_event(spec, remote_events)
            if overlap_ev is not None:
                stats.record_action(
                    SyncActionItem(
                        action=SyncActionType.SKIPPED_OVERLAP,
                        sync_key=spec.sync_key,
                        kind=spec.kind,
                        summary=spec.summary,
                        calendar_name=spec.calendar_name,
                        start=spec.start.isoformat(),
                        end=spec.end.isoformat(),
                        event_id=overlap_ev.event_id,
                        detail=f"Overlaps existing event '{overlap_ev.summary}'",
                    )
                )
                return

        if dry_run:
            stats.record_action(
                SyncActionItem(
                    action=SyncActionType.WOULD_CREATE,
                    sync_key=spec.sync_key,
                    kind=spec.kind,
                    summary=spec.summary,
                    calendar_name=spec.calendar_name,
                    start=spec.start.isoformat(),
                    end=spec.end.isoformat(),
                )
            )
            return

        created = self._sink.create_event(spec)
        self._save_state(spec, created.event_id)
        remote_events.append(created)
        remote_by_key[spec.sync_key] = created
        stats.record_action(
            SyncActionItem(
                action=SyncActionType.CREATED,
                sync_key=spec.sync_key,
                kind=spec.kind,
                summary=spec.summary,
                calendar_name=spec.calendar_name,
                start=spec.start.isoformat(),
                end=spec.end.isoformat(),
                event_id=created.event_id,
            )
        )

    def _find_overlapping_event(
        self,
        spec: CalendarEventSpec,
        remote_events: list[RemoteCalendarEvent],
    ) -> Optional[RemoteCalendarEvent]:
        for existing in remote_events:
            if existing.sync_key == spec.sync_key:
                continue
            ratio = overlap_ratio(spec.start, spec.end, existing.start, existing.end)
            if ratio >= self._cfg.sync.overlap_threshold:
                return existing
        return None

    def _save_state(self, spec: CalendarEventSpec, event_id: str) -> None:
        self._state.upsert_event(
            sync_key=spec.sync_key,
            source=spec.source,
            kind=spec.kind.value,
            calendar_id=spec.calendar_id,
            event_id=event_id,
            content_hash=spec.content_hash,
            start_utc=ensure_utc(spec.start).isoformat(),
            end_utc=ensure_utc(spec.end).isoformat(),
        )

    def _filter_reason(self, record: HealthRecord) -> Optional[str]:
        dur_min = record.duration_seconds / 60.0
        if isinstance(record, ActivityRecord):
            if dur_min < self._cfg.sync.min_activity_minutes:
                return f"Duration {dur_min:.1f}m < min_activity_minutes ({self._cfg.sync.min_activity_minutes}m)"
            include = set(self._cfg.sync.include_activities)
            exclude = set(self._cfg.sync.exclude_activities)
            slug = record.activity_type.lower()
            prefix = slug.split("_")[0]
            if include and slug not in include and prefix not in include:
                return f"Activity '{slug}' not in include_activities"
            if slug in exclude or prefix in exclude:
                return f"Activity '{slug}' excluded by exclude_activities"
            return None

        if isinstance(record, SleepRecord):
            if dur_min < self._cfg.sync.min_sleep_minutes:
                return f"Sleep duration {dur_min:.1f}m < min_sleep_minutes ({self._cfg.sync.min_sleep_minutes}m)"
            if not self._cfg.sync.include_naps and record.is_nap:
                return "Nap excluded by include_naps=false"
            return None
        return None

    @staticmethod
    def _quick_label(record: HealthRecord) -> str:
        if isinstance(record, ActivityRecord):
            return record.display_name or record.activity_type
        return "Nap" if record.is_nap else "Sleep"
