from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from health_cal_sync.auth import TokenProvider
from health_cal_sync.config import GoogleDriveHcConfig, HealthConnectDbConfig
from health_cal_sync.http_client import HttpClient
from health_cal_sync.models import ActivityRecord, SleepRecord
from health_cal_sync.sources.health_connect_db import HealthConnectDbSource

DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"


@dataclass(frozen=True)
class DriveExportFile:
    file_id: str
    name: str
    modified_time: str
    md5_checksum: str
    size: int


class GoogleDriveHealthConnectSource:
    name = "google_drive_hc"

    def __init__(
        self,
        token_provider: TokenProvider,
        config: GoogleDriveHcConfig,
        default_timezone: str = "UTC",
        enrich_metrics: bool = True,
        http_client: Optional[HttpClient] = None,
    ) -> None:
        self._tokens = token_provider
        self._cfg = config
        self._default_tz = default_timezone
        self._enrich_metrics = enrich_metrics
        self._http = http_client or HttpClient()
        self._cached_db_source: Optional[HealthConnectDbSource] = None
        self._last_file: Optional[DriveExportFile] = None

    @property
    def last_file(self) -> Optional[DriveExportFile]:
        return self._last_file

    def fetch_activities(self, since: datetime, until: datetime) -> list[ActivityRecord]:
        return self._ensure_db_source().fetch_activities(since, until)

    def fetch_sleep(self, since: datetime, until: datetime) -> list[SleepRecord]:
        return self._ensure_db_source().fetch_sleep(since, until)

    def find_latest_export(self) -> DriveExportFile:
        escaped_name = self._cfg.file_name.replace("'", "\\'")
        query_parts = [f"name = '{escaped_name}'", "trashed = false"]
        if self._cfg.folder_id:
            escaped_folder = self._cfg.folder_id.replace("'", "\\'")
            query_parts.append(f"'{escaped_folder}' in parents")

        headers = {"Authorization": f"Bearer {self._tokens.get_access_token()}"}
        payload = self._http.request_json(
            "GET",
            DRIVE_FILES_URL,
            headers=headers,
            params={
                "q": " and ".join(query_parts),
                "orderBy": "modifiedTime desc",
                "pageSize": 5,
                "fields": "files(id,name,modifiedTime,md5Checksum,size)",
            },
        )
        files = payload.get("files") or []
        if not files:
            raise FileNotFoundError(
                f"No '{self._cfg.file_name}' file found in Google Drive. "
                "Enable Health Connect -> Manage data -> Backup and restore -> Scheduled export "
                "to Google Drive on your Android phone."
            )
        top: dict[str, Any] = files[0]
        return DriveExportFile(
            file_id=str(top["id"]),
            name=str(top.get("name", self._cfg.file_name)),
            modified_time=str(top.get("modifiedTime", "")),
            md5_checksum=str(top.get("md5Checksum", "")),
            size=int(top.get("size") or 0),
        )

    def download_latest_export(self, force: bool = False) -> Path:
        meta = self.find_latest_export()
        self._last_file = meta
        cache_dir = Path(self._cfg.cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        suffix = meta.md5_checksum[:12] if meta.md5_checksum else meta.file_id[:12]
        local_path = cache_dir / f"{meta.file_id}_{suffix}_{meta.name}"

        if local_path.exists() and not force:
            return local_path

        headers = {"Authorization": f"Bearer {self._tokens.get_access_token()}"}
        content = self._http.request_bytes(
            "GET",
            f"{DRIVE_FILES_URL}/{meta.file_id}",
            headers=headers,
            params={"alt": "media"},
            timeout=120.0,
        )
        local_path.write_bytes(content)
        return local_path

    def _ensure_db_source(self) -> HealthConnectDbSource:
        if self._cached_db_source is None:
            local_zip = self.download_latest_export()
            self._cached_db_source = HealthConnectDbSource(
                config=HealthConnectDbConfig(
                    path=str(local_zip),
                    enrich_metrics=self._enrich_metrics,
                ),
                default_timezone=self._default_tz,
                source_label=self.name,
            )
        return self._cached_db_source
