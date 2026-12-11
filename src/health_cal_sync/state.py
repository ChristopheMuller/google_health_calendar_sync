from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Union

from health_cal_sync.models import SyncStats


@dataclass(frozen=True)
class SyncedEventState:
    sync_key: str
    source: str
    kind: str
    calendar_id: str
    event_id: str
    content_hash: str
    start_utc: str
    end_utc: str
    updated_at: str


class StateStore:
    def __init__(self, path: Union[str, Path]) -> None:
        self._path_str = str(path)
        if self._path_str != ":memory:":
            Path(self._path_str).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path_str)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS synced_events (
                    sync_key TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    calendar_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    start_utc TEXT NOT NULL,
                    end_utc TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_synced_events_calendar
                    ON synced_events(calendar_id, start_utc);
                CREATE TABLE IF NOT EXISTS sync_runs (
                    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    dry_run INTEGER NOT NULL,
                    stats_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kv_metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def get_event(self, sync_key: str) -> Optional[SyncedEventState]:
        row = self._conn.execute(
            "SELECT * FROM synced_events WHERE sync_key = ?",
            (sync_key,),
        ).fetchone()
        if row is None:
            return None
        return SyncedEventState(
            sync_key=row["sync_key"],
            source=row["source"],
            kind=row["kind"],
            calendar_id=row["calendar_id"],
            event_id=row["event_id"],
            content_hash=row["content_hash"],
            start_utc=row["start_utc"],
            end_utc=row["end_utc"],
            updated_at=row["updated_at"],
        )

    def upsert_event(
        self,
        sync_key: str,
        source: str,
        kind: str,
        calendar_id: str,
        event_id: str,
        content_hash: str,
        start_utc: str,
        end_utc: str,
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO synced_events (
                    sync_key, source, kind, calendar_id, event_id,
                    content_hash, start_utc, end_utc, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sync_key) DO UPDATE SET
                    source = excluded.source,
                    kind = excluded.kind,
                    calendar_id = excluded.calendar_id,
                    event_id = excluded.event_id,
                    content_hash = excluded.content_hash,
                    start_utc = excluded.start_utc,
                    end_utc = excluded.end_utc,
                    updated_at = excluded.updated_at
                """,
                (
                    sync_key,
                    source,
                    kind,
                    calendar_id,
                    event_id,
                    content_hash,
                    start_utc,
                    end_utc,
                    now_iso,
                ),
            )

    def delete_event(self, sync_key: str) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM synced_events WHERE sync_key = ?", (sync_key,))

    def count_events(self) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT kind, COUNT(*) AS cnt FROM synced_events GROUP BY kind"
        ).fetchall()
        counts = {row["kind"]: int(row["cnt"]) for row in rows}
        counts["total"] = sum(counts.values())
        return counts

    def record_run(
        self,
        started_at: datetime,
        finished_at: datetime,
        provider: str,
        dry_run: bool,
        stats: SyncStats,
    ) -> None:
        summary = stats.to_dict()
        summary.pop("items", None)
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO sync_runs (started_at, finished_at, provider, dry_run, stats_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    started_at.astimezone(timezone.utc).isoformat(),
                    finished_at.astimezone(timezone.utc).isoformat(),
                    provider,
                    1 if dry_run else 0,
                    json.dumps(summary),
                ),
            )

    def recent_runs(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM sync_runs ORDER BY run_id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            results.append(
                {
                    "run_id": int(row["run_id"]),
                    "started_at": row["started_at"],
                    "finished_at": row["finished_at"],
                    "provider": row["provider"],
                    "dry_run": bool(row["dry_run"]),
                    "stats": json.loads(row["stats_json"]),
                }
            )
        return results

    def get_metadata(self, key: str) -> Optional[str]:
        row = self._conn.execute(
            "SELECT value FROM kv_metadata WHERE key = ?",
            (key,),
        ).fetchone()
        return str(row["value"]) if row is not None else None

    def set_metadata(self, key: str, value: str) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO kv_metadata (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, now_iso),
            )

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> StateStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
