from __future__ import annotations

import sqlite3
import tempfile
import zipfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Optional, Union

from health_cal_sync.config import HealthConnectDbConfig
from health_cal_sync.enums import (
    format_activity_name,
    normalize_activity_type,
    normalize_sleep_stage,
)
from health_cal_sync.models import ActivityRecord, SleepRecord, SleepStage
from health_cal_sync.sources.base import (
    parse_epoch_value,
    safe_float,
    safe_int,
    within_window,
)


@contextmanager
def open_health_connect_sqlite(path: Union[str, Path]) -> Iterator[sqlite3.Connection]:
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"Health Connect export file not found: {target}")

    if zipfile.is_zipfile(target):
        with tempfile.TemporaryDirectory(prefix="hc_export_") as tmp_dir:
            with zipfile.ZipFile(target, "r") as zf:
                db_member = _find_db_member(zf)
                if db_member is None:
                    raise ValueError(
                        f"No SQLite database (.db/.sqlite) found inside ZIP archive: {target}"
                    )
                extracted_path = Path(tmp_dir) / "health_connect_export.db"
                with zf.open(db_member, "r") as src, extracted_path.open("wb") as dst:
                    dst.write(src.read())
            conn = sqlite3.connect(f"file:{extracted_path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
            finally:
                conn.close()
    else:
        conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()


def _find_db_member(zf: zipfile.ZipFile) -> Optional[str]:
    names = zf.namelist()
    for name in names:
        if name.lower().endswith("health_connect_export.db"):
            return name
    for name in names:
        lower = name.lower()
        if lower.endswith(".db") or lower.endswith(".sqlite") or lower.endswith(".sqlite3"):
            return name
    return None


def _table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    return {str(r["name"]) for r in rows}


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(r["name"]) for r in rows}


def _first_present(columns: set[str], candidates: tuple[str, ...]) -> Optional[str]:
    for col in candidates:
        if col in columns:
            return col
    return None


def _load_app_map(conn: sqlite3.Connection, tables: set[str]) -> dict[int, str]:
    if "application_info_table" not in tables:
        return {}
    cols = _table_columns(conn, "application_info_table")
    id_col = _first_present(cols, ("row_id", "id", "_id"))
    pkg_col = _first_present(cols, ("package_name", "app_name"))
    if not id_col or not pkg_col:
        return {}
    name_col = "app_name" if "app_name" in cols else pkg_col
    rows = conn.execute(
        f"SELECT {id_col} AS aid, {pkg_col} AS pkg, {name_col} AS app_name FROM application_info_table"
    ).fetchall()
    result: dict[int, str] = {}
    for row in rows:
        aid = safe_int(row["aid"])
        if aid is not None:
            label = str(row["app_name"] or row["pkg"] or "").strip()
            if label:
                result[aid] = label
    return result


class HealthConnectDbSource:
    name = "health_connect_db"

    def __init__(
        self,
        config: HealthConnectDbConfig,
        default_timezone: str = "UTC",
        source_label: Optional[str] = None,
    ) -> None:
        self._cfg = config
        self._default_tz = default_timezone
        if source_label:
            self.name = source_label

    def fetch_activities(self, since: datetime, until: datetime) -> list[ActivityRecord]:
        with open_health_connect_sqlite(self._cfg.path) as conn:
            return self._read_exercises(conn, since, until)

    def fetch_sleep(self, since: datetime, until: datetime) -> list[SleepRecord]:
        with open_health_connect_sqlite(self._cfg.path) as conn:
            return self._read_sleep(conn, since, until)

    def _read_exercises(
        self,
        conn: sqlite3.Connection,
        since: datetime,
        until: datetime,
    ) -> list[ActivityRecord]:
        tables = _table_names(conn)
        table = "exercise_session_record_table"
        if table not in tables:
            return []
        cols = _table_columns(conn, table)
        start_col = _first_present(cols, ("start_time", "start_time_millis"))
        end_col = _first_present(cols, ("end_time", "end_time_millis"))
        type_col = _first_present(cols, ("exercise_type", "activity_type"))
        if not start_col or not end_col or not type_col:
            return []

        id_col = _first_present(cols, ("uuid", "row_id", "id", "client_record_id"))
        start_off_col = _first_present(cols, ("start_zone_offset", "zone_offset"))
        end_off_col = _first_present(cols, ("end_zone_offset", "start_zone_offset", "zone_offset"))
        title_col = _first_present(cols, ("title", "name"))
        notes_col = _first_present(cols, ("notes", "description"))
        app_col = _first_present(cols, ("app_info_id", "app_id"))

        apps = _load_app_map(conn, tables)
        rows = conn.execute(f"SELECT * FROM {table} ORDER BY {start_col} ASC").fetchall()

        records: list[ActivityRecord] = []
        for row in rows:
            raw_start = row[start_col]
            raw_end = row[end_col]
            if raw_start is None or raw_end is None:
                continue
            start_off = row[start_off_col] if start_off_col else None
            end_off = row[end_off_col] if end_off_col else start_off
            start = parse_epoch_value(raw_start, zone_offset=start_off, default_tz=self._default_tz)
            end = parse_epoch_value(raw_end, zone_offset=end_off, default_tz=self._default_tz)
            if end <= start or not within_window(start, end, since, until):
                continue

            raw_type = row[type_col]
            if isinstance(raw_type, str) and raw_type.isdigit():
                raw_type = int(raw_type)
            slug = normalize_activity_type(raw_type)
            title = str(row[title_col]).strip() if (title_col and row[title_col]) else None
            display_name = format_activity_name(slug, title)
            notes = str(row[notes_col]).strip() if (notes_col and row[notes_col]) else None

            raw_id = row[id_col] if id_col else None
            if isinstance(raw_id, bytes):
                ext_id = raw_id.hex()
            else:
                ext_id = str(raw_id) if raw_id is not None else ""

            app_id = safe_int(row[app_col]) if app_col else None
            origin_app = apps.get(app_id) if app_id is not None else None

            distance_m: Optional[float] = None
            calories_kcal: Optional[float] = None
            steps: Optional[int] = None
            avg_hr: Optional[float] = None

            if self._cfg.enrich_metrics and isinstance(raw_start, (int, float)) and isinstance(raw_end, (int, float)):
                start_raw_num = int(raw_start)
                end_raw_num = int(raw_end)
                distance_m = _sum_interval_metric(
                    conn,
                    tables,
                    "distance_record_table",
                    ("distance",),
                    start_raw_num,
                    end_raw_num,
                    app_id,
                )
                energy_cal = _sum_interval_metric(
                    conn,
                    tables,
                    "active_calories_burned_record_table",
                    ("energy",),
                    start_raw_num,
                    end_raw_num,
                    app_id,
                )
                if energy_cal is None:
                    energy_cal = _sum_interval_metric(
                        conn,
                        tables,
                        "total_calories_burned_record_table",
                        ("energy",),
                        start_raw_num,
                        end_raw_num,
                        app_id,
                    )
                if energy_cal is not None and energy_cal > 0:
                    calories_kcal = energy_cal / 1000.0
                steps_val = _sum_interval_metric(
                    conn,
                    tables,
                    "steps_record_table",
                    ("count",),
                    start_raw_num,
                    end_raw_num,
                    app_id,
                )
                steps = safe_int(steps_val) if steps_val and steps_val > 0 else None
                avg_hr = _avg_heart_rate(conn, tables, start_raw_num, end_raw_num, app_id)

            records.append(
                ActivityRecord(
                    source=self.name,
                    external_id=ext_id,
                    activity_type=slug,
                    display_name=display_name,
                    start=start,
                    end=end,
                    distance_meters=distance_m if (distance_m and distance_m > 0) else None,
                    calories_kcal=calories_kcal if (calories_kcal and calories_kcal > 0) else None,
                    steps=steps,
                    average_heart_rate=avg_hr,
                    notes=notes,
                    origin_app=origin_app,
                )
            )
        return records

    def _read_sleep(
        self,
        conn: sqlite3.Connection,
        since: datetime,
        until: datetime,
    ) -> list[SleepRecord]:
        tables = _table_names(conn)
        table = "sleep_session_record_table"
        if table not in tables:
            return []
        cols = _table_columns(conn, table)
        start_col = _first_present(cols, ("start_time", "start_time_millis"))
        end_col = _first_present(cols, ("end_time", "end_time_millis"))
        if not start_col or not end_col:
            return []

        pk_col = _first_present(cols, ("row_id", "id", "_id"))
        id_col = _first_present(cols, ("uuid", "row_id", "id", "client_record_id"))
        start_off_col = _first_present(cols, ("start_zone_offset", "zone_offset"))
        end_off_col = _first_present(cols, ("end_zone_offset", "start_zone_offset", "zone_offset"))
        notes_col = _first_present(cols, ("notes", "title"))
        app_col = _first_present(cols, ("app_info_id", "app_id"))

        apps = _load_app_map(conn, tables)
        stages_by_parent = _load_sleep_stages(conn, tables, self._default_tz)
        rows = conn.execute(f"SELECT * FROM {table} ORDER BY {start_col} ASC").fetchall()

        records: list[SleepRecord] = []
        for row in rows:
            raw_start = row[start_col]
            raw_end = row[end_col]
            if raw_start is None or raw_end is None:
                continue
            start_off = row[start_off_col] if start_off_col else None
            end_off = row[end_off_col] if end_off_col else start_off
            start = parse_epoch_value(raw_start, zone_offset=start_off, default_tz=self._default_tz)
            end = parse_epoch_value(raw_end, zone_offset=end_off, default_tz=self._default_tz)
            if end <= start or not within_window(start, end, since, until):
                continue

            raw_id = row[id_col] if id_col else None
            if isinstance(raw_id, bytes):
                ext_id = raw_id.hex()
            else:
                ext_id = str(raw_id) if raw_id is not None else ""

            parent_key = str(row[pk_col]) if (pk_col and row[pk_col] is not None) else ext_id
            session_stages = stages_by_parent.get(parent_key, [])
            if start_off is not None and session_stages:
                session_stages = [
                    SleepStage(
                        stage=st.stage,
                        start=parse_epoch_value(st.start, zone_offset=start_off, default_tz=self._default_tz),
                        end=parse_epoch_value(st.end, zone_offset=end_off, default_tz=self._default_tz),
                    )
                    for st in session_stages
                ]

            notes = str(row[notes_col]).strip() if (notes_col and row[notes_col]) else None
            app_id = safe_int(row[app_col]) if app_col else None
            origin_app = apps.get(app_id) if app_id is not None else None

            records.append(
                SleepRecord(
                    source=self.name,
                    external_id=ext_id,
                    start=start,
                    end=end,
                    stages=session_stages,
                    notes=notes,
                    origin_app=origin_app,
                )
            )
        return records


def _load_sleep_stages(
    conn: sqlite3.Connection,
    tables: set[str],
    default_tz: str,
) -> dict[str, list[SleepStage]]:
    if "sleep_stages_table" not in tables:
        return {}
    cols = _table_columns(conn, "sleep_stages_table")
    parent_col = _first_present(cols, ("parent_key", "sleep_session_id", "session_id"))
    start_col = _first_present(cols, ("stage_start_time", "start_time"))
    end_col = _first_present(cols, ("stage_end_time", "end_time"))
    type_col = _first_present(cols, ("stage_type", "stage"))
    if not parent_col or not start_col or not end_col or not type_col:
        return {}

    grouped: dict[str, list[SleepStage]] = {}
    rows = conn.execute(
        f"SELECT {parent_col} AS pkey, {start_col} AS s_start, {end_col} AS s_end, {type_col} AS s_type "
        f"FROM sleep_stages_table ORDER BY {start_col} ASC"
    ).fetchall()
    for row in rows:
        if row["pkey"] is None or row["s_start"] is None or row["s_end"] is None:
            continue
        start = parse_epoch_value(row["s_start"], default_tz=default_tz)
        end = parse_epoch_value(row["s_end"], default_tz=default_tz)
        if end <= start:
            continue
        raw_stage = row["s_type"]
        if isinstance(raw_stage, str) and raw_stage.isdigit():
            raw_stage = int(raw_stage)
        stage_enum = normalize_sleep_stage(raw_stage)
        key = str(row["pkey"])
        grouped.setdefault(key, []).append(SleepStage(stage=stage_enum, start=start, end=end))
    return grouped


def _sum_interval_metric(
    conn: sqlite3.Connection,
    tables: set[str],
    table: str,
    value_cols: tuple[str, ...],
    start_raw: int,
    end_raw: int,
    app_id: Optional[int],
) -> Optional[float]:
    if table not in tables:
        return None
    cols = _table_columns(conn, table)
    val_col = _first_present(cols, value_cols)
    start_col = _first_present(cols, ("start_time", "start_time_millis"))
    end_col = _first_present(cols, ("end_time", "end_time_millis"))
    if not val_col or not start_col or not end_col:
        return None

    app_col = _first_present(cols, ("app_info_id", "app_id"))
    if app_col and app_id is not None:
        row = conn.execute(
            f"SELECT SUM({val_col}) AS total FROM {table} "
            f"WHERE {start_col} >= ? AND {end_col} <= ? AND {app_col} = ?",
            (start_raw - 60000, end_raw + 60000, app_id),
        ).fetchone()
        val = safe_float(row["total"]) if row is not None else None
        if val is not None and val > 0:
            return val

    row = conn.execute(
        f"SELECT SUM({val_col}) AS total FROM {table} WHERE {start_col} >= ? AND {end_col} <= ?",
        (start_raw - 60000, end_raw + 60000),
    ).fetchone()
    return safe_float(row["total"]) if row is not None else None


def _avg_heart_rate(
    conn: sqlite3.Connection,
    tables: set[str],
    start_raw: int,
    end_raw: int,
    app_id: Optional[int],
) -> Optional[float]:
    if "heart_rate_record_series_table" not in tables:
        return None
    series_cols = _table_columns(conn, "heart_rate_record_series_table")
    bpm_col = _first_present(series_cols, ("beats_per_minute", "bpm"))
    ts_col = _first_present(series_cols, ("epoch_millis", "time", "timestamp"))
    if not bpm_col or not ts_col:
        return None

    parent_col = _first_present(series_cols, ("parent_key",))
    if (
        app_id is not None
        and parent_col
        and "heart_rate_record_table" in tables
    ):
        hr_cols = _table_columns(conn, "heart_rate_record_table")
        hr_pk = _first_present(hr_cols, ("row_id", "id"))
        hr_app = _first_present(hr_cols, ("app_info_id", "app_id"))
        if hr_pk and hr_app:
            row = conn.execute(
                f"SELECT AVG(s.{bpm_col}) AS avg_bpm "
                f"FROM heart_rate_record_series_table s "
                f"JOIN heart_rate_record_table p ON s.{parent_col} = p.{hr_pk} "
                f"WHERE s.{ts_col} >= ? AND s.{ts_col} <= ? AND p.{hr_app} = ?",
                (start_raw, end_raw, app_id),
            ).fetchone()
            val = safe_float(row["avg_bpm"]) if row is not None else None
            if val is not None and val > 0:
                return val

    row = conn.execute(
        f"SELECT AVG({bpm_col}) AS avg_bpm FROM heart_rate_record_series_table "
        f"WHERE {ts_col} >= ? AND {ts_col} <= ?",
        (start_raw, end_raw),
    ).fetchone()
    val = safe_float(row["avg_bpm"]) if row is not None else None
    return val if (val is not None and val > 0) else None


def inspect_export_database(path: Union[str, Path]) -> dict[str, Any]:
    with open_health_connect_sqlite(path) as conn:
        tables = sorted(_table_names(conn))
        summary: dict[str, Any] = {
            "path": str(path),
            "table_count": len(tables),
            "has_exercises": "exercise_session_record_table" in tables,
            "has_sleep": "sleep_session_record_table" in tables,
            "has_sleep_stages": "sleep_stages_table" in tables,
            "counts": {},
            "apps": [],
        }
        for target in (
            "exercise_session_record_table",
            "sleep_session_record_table",
            "sleep_stages_table",
            "distance_record_table",
            "steps_record_table",
            "total_calories_burned_record_table",
            "active_calories_burned_record_table",
            "heart_rate_record_series_table",
        ):
            if target in tables:
                row = conn.execute(f"SELECT COUNT(*) AS cnt FROM {target}").fetchone()
                summary["counts"][target] = int(row["cnt"])
        summary["apps"] = sorted(set(_load_app_map(conn, set(tables)).values()))
        return summary
