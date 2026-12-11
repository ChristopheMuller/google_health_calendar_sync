from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

DEFAULT_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly",
    "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/drive.readonly",
)

HEALTH_API_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly",
    "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
    "https://www.googleapis.com/auth/calendar",
)

DRIVE_HC_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/calendar",
)

CALENDAR_ONLY_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/calendar",
)


@dataclass
class GoogleHealthApiConfig:
    base_url: str = "https://health.googleapis.com/v4"
    use_reconcile: bool = True
    data_source_family: Optional[str] = "users/me/dataSourceFamilies/all-sources"
    page_size: int = 25


@dataclass
class HealthConnectDbConfig:
    path: str = "exports/health_connect_export.zip"
    enrich_metrics: bool = True


@dataclass
class GoogleDriveHcConfig:
    file_name: str = "health_connect_export.zip"
    folder_id: Optional[str] = None
    cache_dir: str = ".cache/drive_exports"


@dataclass
class TakeoutConfig:
    path: str = "takeout/"
    default_timezone: str = "Europe/London"


@dataclass
class WebhookConfig:
    host: str = "127.0.0.1"
    port: int = 8787
    secret_env: str = "HEALTH_CAL_WEBHOOK_SECRET"


@dataclass
class SourceConfig:
    provider: str = "google_health_api"
    google_health_api: GoogleHealthApiConfig = field(default_factory=GoogleHealthApiConfig)
    health_connect_db: HealthConnectDbConfig = field(default_factory=HealthConnectDbConfig)
    google_drive_hc: GoogleDriveHcConfig = field(default_factory=GoogleDriveHcConfig)
    takeout: TakeoutConfig = field(default_factory=TakeoutConfig)
    webhook: WebhookConfig = field(default_factory=WebhookConfig)


@dataclass
class AuthConfig:
    client_secrets_path: str = "secrets/client_secret.json"
    token_path: str = "secrets/token.json"
    health_token_path: str = "secrets/health_token.json"
    scopes: list[str] = field(default_factory=lambda: list(DEFAULT_SCOPES))


@dataclass
class CalendarsConfig:
    backend: str = "google_calendar_api"
    activities: str = "Activities"
    sleep: str = "Sleep"
    activity_overrides: dict[str, str] = field(default_factory=dict)
    auto_create_missing: bool = True
    activity_calendar_color: str = "10"
    sleep_calendar_color: str = "17"


@dataclass
class SyncConfig:
    lookback_days: int = 14
    min_activity_minutes: float = 5.0
    min_sleep_minutes: float = 20.0
    include_activities: list[str] = field(default_factory=list)
    exclude_activities: list[str] = field(default_factory=list)
    include_naps: bool = True
    skip_existing_overlaps: bool = True
    overlap_threshold: float = 0.75
    dedup_tolerance_seconds: int = 120
    state_db_path: str = "state.db"
    event_transparency: str = "transparent"
    disable_reminders: bool = True
    include_emoji: bool = True
    include_hypnogram: bool = True
    activity_color_id: Optional[str] = None
    sleep_color_id: Optional[str] = None


@dataclass
class AppConfig:
    timezone: str = "Europe/London"
    source: SourceConfig = field(default_factory=SourceConfig)
    auth: AuthConfig = field(default_factory=AuthConfig)
    calendars: CalendarsConfig = field(default_factory=CalendarsConfig)
    sync: SyncConfig = field(default_factory=SyncConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "timezone": self.timezone,
            "source": {
                "provider": self.source.provider,
                "google_health_api": {
                    "base_url": self.source.google_health_api.base_url,
                    "use_reconcile": self.source.google_health_api.use_reconcile,
                    "data_source_family": self.source.google_health_api.data_source_family,
                    "page_size": self.source.google_health_api.page_size,
                },
                "health_connect_db": {
                    "path": self.source.health_connect_db.path,
                    "enrich_metrics": self.source.health_connect_db.enrich_metrics,
                },
                "google_drive_hc": {
                    "file_name": self.source.google_drive_hc.file_name,
                    "folder_id": self.source.google_drive_hc.folder_id,
                    "cache_dir": self.source.google_drive_hc.cache_dir,
                },
                "takeout": {
                    "path": self.source.takeout.path,
                    "default_timezone": self.source.takeout.default_timezone,
                },
                "webhook": {
                    "host": self.source.webhook.host,
                    "port": self.source.webhook.port,
                    "secret_env": self.source.webhook.secret_env,
                },
            },
            "auth": {
                "client_secrets_path": self.auth.client_secrets_path,
                "token_path": self.auth.token_path,
                "health_token_path": self.auth.health_token_path,
                "scopes": list(self.auth.scopes),
            },
            "calendars": {
                "backend": self.calendars.backend,
                "activities": self.calendars.activities,
                "sleep": self.calendars.sleep,
                "activity_overrides": dict(self.calendars.activity_overrides),
                "auto_create_missing": self.calendars.auto_create_missing,
                "activity_calendar_color": self.calendars.activity_calendar_color,
                "sleep_calendar_color": self.calendars.sleep_calendar_color,
            },
            "sync": {
                "lookback_days": self.sync.lookback_days,
                "min_activity_minutes": self.sync.min_activity_minutes,
                "min_sleep_minutes": self.sync.min_sleep_minutes,
                "include_activities": list(self.sync.include_activities),
                "exclude_activities": list(self.sync.exclude_activities),
                "include_naps": self.sync.include_naps,
                "skip_existing_overlaps": self.sync.skip_existing_overlaps,
                "overlap_threshold": self.sync.overlap_threshold,
                "dedup_tolerance_seconds": self.sync.dedup_tolerance_seconds,
                "state_db_path": self.sync.state_db_path,
                "event_transparency": self.sync.event_transparency,
                "disable_reminders": self.sync.disable_reminders,
                "include_emoji": self.sync.include_emoji,
                "include_hypnogram": self.sync.include_hypnogram,
                "activity_color_id": self.sync.activity_color_id,
                "sleep_color_id": self.sync.sleep_color_id,
            },
        }


def is_health_scope(scope: str) -> bool:
    return scope.startswith("https://www.googleapis.com/auth/googlehealth.")


def split_scopes(scopes: list[str]) -> tuple[list[str], list[str]]:
    health_scopes = [s for s in scopes if is_health_scope(s)]
    workspace_scopes = [s for s in scopes if not is_health_scope(s)]
    return health_scopes, workspace_scopes


def scopes_for_provider(provider: str, calendar_backend: str) -> list[str]:
    scopes: list[str] = []
    if provider == "google_health_api":
        scopes.extend(
            [
                "https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly",
                "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
            ]
        )
    elif provider == "google_drive_hc":
        scopes.append("https://www.googleapis.com/auth/drive.readonly")
    if calendar_backend == "google_calendar_api":
        scopes.append("https://www.googleapis.com/auth/calendar")
    return scopes


def load_config(path: Optional[UnionPath] = None) -> AppConfig:
    env_config = os.environ.get("HEALTH_CAL_CONFIG")
    resolved_path: Optional[Path]
    if path is not None:
        resolved_path = Path(path)
    elif env_config:
        resolved_path = Path(env_config)
    elif Path("config.json").exists():
        resolved_path = Path("config.json")
    else:
        resolved_path = None

    raw: dict[str, Any] = {}
    if resolved_path is not None:
        if not resolved_path.exists():
            raise FileNotFoundError(f"Config file not found: {resolved_path}")
        raw = json.loads(resolved_path.read_text(encoding="utf-8"))

    cfg = _parse_config_dict(raw)
    _apply_env_overrides(cfg)
    _validate_config(cfg)
    return cfg


UnionPath = Union[str, Path]


def _parse_config_dict(raw: dict[str, Any]) -> AppConfig:
    src_raw = raw.get("source", {})
    gha_raw = src_raw.get("google_health_api", {})
    hcdb_raw = src_raw.get("health_connect_db", {})
    gdrive_raw = src_raw.get("google_drive_hc", {})
    takeout_raw = src_raw.get("takeout", {})
    webhook_raw = src_raw.get("webhook", {})
    auth_raw = raw.get("auth", {})
    cal_raw = raw.get("calendars", {})
    sync_raw = raw.get("sync", {})

    tz = str(raw.get("timezone", "Europe/London"))
    source = SourceConfig(
        provider=str(src_raw.get("provider", "google_health_api")),
        google_health_api=GoogleHealthApiConfig(
            base_url=str(gha_raw.get("base_url", "https://health.googleapis.com/v4")).rstrip("/"),
            use_reconcile=bool(gha_raw.get("use_reconcile", True)),
            data_source_family=gha_raw.get(
                "data_source_family",
                "users/me/dataSourceFamilies/all-sources",
            ),
            page_size=min(25, max(1, int(gha_raw.get("page_size", 25)))),
        ),
        health_connect_db=HealthConnectDbConfig(
            path=str(hcdb_raw.get("path", "exports/health_connect_export.zip")),
            enrich_metrics=bool(hcdb_raw.get("enrich_metrics", True)),
        ),
        google_drive_hc=GoogleDriveHcConfig(
            file_name=str(gdrive_raw.get("file_name", "health_connect_export.zip")),
            folder_id=gdrive_raw.get("folder_id"),
            cache_dir=str(gdrive_raw.get("cache_dir", ".cache/drive_exports")),
        ),
        takeout=TakeoutConfig(
            path=str(takeout_raw.get("path", "takeout/")),
            default_timezone=str(takeout_raw.get("default_timezone", tz)),
        ),
        webhook=WebhookConfig(
            host=str(webhook_raw.get("host", "127.0.0.1")),
            port=int(webhook_raw.get("port", 8787)),
            secret_env=str(webhook_raw.get("secret_env", "HEALTH_CAL_WEBHOOK_SECRET")),
        ),
    )

    auth = AuthConfig(
        client_secrets_path=str(auth_raw.get("client_secrets_path", "secrets/client_secret.json")),
        token_path=str(auth_raw.get("token_path", "secrets/token.json")),
        health_token_path=str(auth_raw.get("health_token_path", "secrets/health_token.json")),
        scopes=list(auth_raw.get("scopes", DEFAULT_SCOPES)),
    )

    calendars = CalendarsConfig(
        backend=str(cal_raw.get("backend", "google_calendar_api")),
        activities=str(cal_raw.get("activities", "Activities")),
        sleep=str(cal_raw.get("sleep", "Sleep")),
        activity_overrides={
            str(k).strip().lower(): str(v)
            for k, v in dict(cal_raw.get("activity_overrides", {})).items()
        },
        auto_create_missing=bool(cal_raw.get("auto_create_missing", True)),
        activity_calendar_color=str(cal_raw.get("activity_calendar_color", "10")),
        sleep_calendar_color=str(cal_raw.get("sleep_calendar_color", "17")),
    )

    sync = SyncConfig(
        lookback_days=int(sync_raw.get("lookback_days", 14)),
        min_activity_minutes=float(sync_raw.get("min_activity_minutes", 5.0)),
        min_sleep_minutes=float(sync_raw.get("min_sleep_minutes", 20.0)),
        include_activities=[str(x).lower() for x in sync_raw.get("include_activities", [])],
        exclude_activities=[str(x).lower() for x in sync_raw.get("exclude_activities", [])],
        include_naps=bool(sync_raw.get("include_naps", True)),
        skip_existing_overlaps=bool(sync_raw.get("skip_existing_overlaps", True)),
        overlap_threshold=float(sync_raw.get("overlap_threshold", 0.75)),
        dedup_tolerance_seconds=int(sync_raw.get("dedup_tolerance_seconds", 120)),
        state_db_path=str(sync_raw.get("state_db_path", "state.db")),
        event_transparency=str(sync_raw.get("event_transparency", "transparent")),
        disable_reminders=bool(sync_raw.get("disable_reminders", True)),
        include_emoji=bool(sync_raw.get("include_emoji", True)),
        include_hypnogram=bool(sync_raw.get("include_hypnogram", True)),
        activity_color_id=sync_raw.get("activity_color_id"),
        sleep_color_id=sync_raw.get("sleep_color_id"),
    )

    return AppConfig(
        timezone=tz,
        source=source,
        auth=auth,
        calendars=calendars,
        sync=sync,
    )


def _apply_env_overrides(cfg: AppConfig) -> None:
    if os.environ.get("HEALTH_CAL_TIMEZONE"):
        cfg.timezone = os.environ["HEALTH_CAL_TIMEZONE"]
    if os.environ.get("HEALTH_CAL_PROVIDER"):
        cfg.source.provider = os.environ["HEALTH_CAL_PROVIDER"]
    if os.environ.get("HEALTH_CAL_CALENDAR_BACKEND"):
        cfg.calendars.backend = os.environ["HEALTH_CAL_CALENDAR_BACKEND"]
    if os.environ.get("HEALTH_CAL_CLIENT_SECRETS"):
        cfg.auth.client_secrets_path = os.environ["HEALTH_CAL_CLIENT_SECRETS"]
    if os.environ.get("HEALTH_CAL_TOKEN_PATH"):
        cfg.auth.token_path = os.environ["HEALTH_CAL_TOKEN_PATH"]
    if os.environ.get("HEALTH_CAL_HEALTH_TOKEN_PATH"):
        cfg.auth.health_token_path = os.environ["HEALTH_CAL_HEALTH_TOKEN_PATH"]
    if os.environ.get("HEALTH_CAL_STATE_DB"):
        cfg.sync.state_db_path = os.environ["HEALTH_CAL_STATE_DB"]
    if os.environ.get("HEALTH_CAL_ACTIVITIES_CALENDAR"):
        cfg.calendars.activities = os.environ["HEALTH_CAL_ACTIVITIES_CALENDAR"]
    if os.environ.get("HEALTH_CAL_SLEEP_CALENDAR"):
        cfg.calendars.sleep = os.environ["HEALTH_CAL_SLEEP_CALENDAR"]
    if os.environ.get("HEALTH_CAL_ACTIVITY_OVERRIDES"):
        raw_overrides = json.loads(os.environ["HEALTH_CAL_ACTIVITY_OVERRIDES"])
        if isinstance(raw_overrides, dict):
            cfg.calendars.activity_overrides = {
                str(k).strip().lower(): str(v) for k, v in raw_overrides.items()
            }
    if os.environ.get("HEALTH_CAL_EXPORT_PATH"):
        cfg.source.health_connect_db.path = os.environ["HEALTH_CAL_EXPORT_PATH"]
    if os.environ.get("HEALTH_CAL_TAKEOUT_PATH"):
        cfg.source.takeout.path = os.environ["HEALTH_CAL_TAKEOUT_PATH"]


def _validate_config(cfg: AppConfig) -> None:
    valid_providers = {
        "google_health_api",
        "health_connect_db",
        "google_drive_hc",
        "takeout",
        "webhook",
    }
    if cfg.source.provider not in valid_providers:
        raise ValueError(
            f"Unsupported source.provider '{cfg.source.provider}'. "
            f"Choose one of: {sorted(valid_providers)}"
        )
    valid_backends = {"google_calendar_api", "gcalendar_cli"}
    if cfg.calendars.backend not in valid_backends:
        raise ValueError(
            f"Unsupported calendars.backend '{cfg.calendars.backend}'. "
            f"Choose one of: {sorted(valid_backends)}"
        )
    if not (0.0 < cfg.sync.overlap_threshold <= 1.0):
        raise ValueError("sync.overlap_threshold must be in (0.0, 1.0]")
    if cfg.sync.event_transparency not in {"transparent", "opaque"}:
        raise ValueError("sync.event_transparency must be 'transparent' or 'opaque'")


def write_default_config(target: UnionPath, cfg: Optional[AppConfig] = None) -> Path:
    dest = Path(target)
    payload = (cfg or AppConfig()).to_dict()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return dest
