from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from health_cal_sync import __version__
from health_cal_sync.auth import AuthError, GoogleOAuthManager, load_client_credentials
from health_cal_sync.config import (
    AppConfig,
    is_health_scope,
    load_config,
    scopes_for_provider,
    split_scopes,
    write_default_config,
)
from health_cal_sync.engine import SyncEngine
from health_cal_sync.router import CalendarRouter
from health_cal_sync.sinks.base import CalendarSink
from health_cal_sync.sinks.gcalendar_cli import GCalendarCliSink
from health_cal_sync.sinks.google_calendar_api import GoogleCalendarApiSink
from health_cal_sync.sources.base import HealthSource, get_zoneinfo, parse_rfc3339
from health_cal_sync.sources.google_drive_hc import GoogleDriveHealthConnectSource
from health_cal_sync.sources.google_health_api import GoogleHealthApiSource
from health_cal_sync.sources.health_connect_db import (
    HealthConnectDbSource,
    inspect_export_database,
)
from health_cal_sync.sources.takeout import TakeoutSource
from health_cal_sync.sources.webhook import WebhookServer
from health_cal_sync.state import StateStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="health-cal-sync",
        description="Sync Google Health, Health Connect, and Takeout activity & sleep data to Google Calendar.",
    )
    parser.add_argument("--version", action="version", version=f"health-cal-sync {__version__}")
    parser.add_argument("--config", help="Path to config.json")
    sub = parser.add_subparsers(dest="command", required=True)

    p_sync = sub.add_parser("sync", help="Fetch health data and sync to Google Calendar")
    p_sync.add_argument("--provider", choices=["google_health_api", "health_connect_db", "google_drive_hc", "takeout"])
    p_sync.add_argument("--calendar-backend", choices=["google_calendar_api", "gcalendar_cli"])
    p_sync.add_argument("--days", type=int, help="Lookback window in days")
    p_sync.add_argument("--since", help="Window start (YYYY-MM-DD or RFC3339)")
    p_sync.add_argument("--until", help="Window end (YYYY-MM-DD or RFC3339)")
    p_sync.add_argument("--export-path", help="Override path for health_connect_db export .zip/.db")
    p_sync.add_argument("--takeout-path", help="Override path for Google Takeout folder or .zip")
    p_sync.add_argument("--activities-only", action="store_true", help="Sync activities only")
    p_sync.add_argument("--sleep-only", action="store_true", help="Sync sleep only")
    p_sync.add_argument("--dry-run", action="store_true", help="Preview changes without mutating Google Calendar")
    p_sync.add_argument("--force-overlaps", action="store_true", help="Create events even if overlapping non-managed events exist")
    p_sync.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary")

    p_auth = sub.add_parser("auth", help="Manage Google OAuth 2.0 authentication")
    auth_sub = p_auth.add_subparsers(dest="auth_command", required=True)
    p_login = auth_sub.add_parser("login", help="Authorize with Google OAuth 2.0")
    p_login.add_argument("--no-browser", action="store_true", help="Print auth URL without opening a browser")
    p_login.add_argument("--port", type=int, default=0, help="Local callback port (default: ephemeral)")
    p_login.add_argument("--minimal-scopes", action="store_true", help="Request only scopes needed by configured provider and backend")
    p_login.add_argument("--target", choices=["all", "health", "calendar"], default="all", help="Which isolated OAuth token to authorize")
    auth_sub.add_parser("status", help="Inspect stored OAuth token status")
    p_export = auth_sub.add_parser("export-secret", help="Print token JSON suitable for CI secrets")
    p_export.add_argument("--target", choices=["calendar", "health"], default="calendar", help="Which token to export")

    p_init_cfg = sub.add_parser("init-config", help="Write a starter config.json")
    p_init_cfg.add_argument("--output", default="config.json", help="Destination config path")
    p_init_cfg.add_argument("--provider", default="google_health_api", choices=["google_health_api", "health_connect_db", "google_drive_hc", "takeout", "webhook"])
    p_init_cfg.add_argument("--calendar-backend", default="google_calendar_api", choices=["google_calendar_api", "gcalendar_cli"])
    p_init_cfg.add_argument("--timezone", default="Europe/London")
    p_init_cfg.add_argument("--activities-cal", default="Activities")
    p_init_cfg.add_argument("--sleep-cal", default="Sleep")
    p_init_cfg.add_argument("--force", action="store_true", help="Overwrite existing file")

    p_init_cals = sub.add_parser("init-calendars", help="Ensure configured Google Calendars exist")
    p_init_cals.add_argument("--calendar-backend", choices=["google_calendar_api", "gcalendar_cli"])
    p_init_cals.add_argument("--json", action="store_true", dest="as_json")

    p_cals = sub.add_parser("calendars", help="List available Google Calendars")
    p_cals.add_argument("--calendar-backend", choices=["google_calendar_api", "gcalendar_cli"])
    p_cals.add_argument("--json", action="store_true", dest="as_json")

    p_inspect = sub.add_parser("inspect-export", help="Inspect a local Health Connect .zip or .db export")
    p_inspect.add_argument("path", help="Path to health_connect_export.zip or .db")
    p_inspect.add_argument("--json", action="store_true", dest="as_json")

    p_status = sub.add_parser("status", help="Show local sync ledger statistics and recent runs")
    p_status.add_argument("--limit", type=int, default=10)
    p_status.add_argument("--json", action="store_true", dest="as_json")

    p_doctor = sub.add_parser("doctor", help="Check config, OAuth credentials, and calendar connectivity")
    p_doctor.add_argument("--calendar-backend", choices=["google_calendar_api", "gcalendar_cli"])
    p_doctor.add_argument("--json", action="store_true", dest="as_json")

    p_serve = sub.add_parser("serve", help="Run real-time HTTP webhook server for Android Health Connect bridges")
    p_serve.add_argument("--host", help="Bind host (default from config)")
    p_serve.add_argument("--port", type=int, help="Bind port (default from config)")
    p_serve.add_argument("--calendar-backend", choices=["google_calendar_api", "gcalendar_cli"])
    p_serve.add_argument("--dry-run", action="store_true", help="Dry-run incoming webhook events")

    return parser


def _build_workspace_oauth(cfg: AppConfig) -> GoogleOAuthManager:
    _, workspace_scopes = split_scopes(cfg.auth.scopes)
    return GoogleOAuthManager(
        client_secrets_path=Path(cfg.auth.client_secrets_path),
        token_path=Path(cfg.auth.token_path),
        scopes=workspace_scopes,
        token_env_var="GOOGLE_TOKEN_JSON",
        refresh_env_var="GOOGLE_REFRESH_TOKEN",
    )


def _build_health_oauth(cfg: AppConfig) -> GoogleOAuthManager:
    health_scopes, _ = split_scopes(cfg.auth.scopes)
    if not health_scopes:
        health_scopes = [
            "https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly",
            "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
        ]
    return GoogleOAuthManager(
        client_secrets_path=Path(cfg.auth.client_secrets_path),
        token_path=Path(cfg.auth.health_token_path),
        scopes=health_scopes,
        token_env_var="GOOGLE_HEALTH_TOKEN_JSON",
        refresh_env_var="GOOGLE_HEALTH_REFRESH_TOKEN",
    )


def _build_sink(cfg: AppConfig, workspace_oauth: GoogleOAuthManager) -> CalendarSink:
    if cfg.calendars.backend == "gcalendar_cli":
        return GCalendarCliSink()
    return GoogleCalendarApiSink(token_provider=workspace_oauth)


def _build_source(
    cfg: AppConfig,
    health_oauth: GoogleOAuthManager,
    workspace_oauth: GoogleOAuthManager,
) -> HealthSource:
    provider = cfg.source.provider
    if provider == "google_health_api":
        return GoogleHealthApiSource(
            token_provider=health_oauth,
            config=cfg.source.google_health_api,
            default_timezone=cfg.timezone,
        )
    if provider == "health_connect_db":
        return HealthConnectDbSource(
            config=cfg.source.health_connect_db,
            default_timezone=cfg.timezone,
        )
    if provider == "google_drive_hc":
        return GoogleDriveHealthConnectSource(
            token_provider=workspace_oauth,
            config=cfg.source.google_drive_hc,
            default_timezone=cfg.timezone,
            enrich_metrics=cfg.source.health_connect_db.enrich_metrics,
        )
    if provider == "takeout":
        return TakeoutSource(
            config=cfg.source.takeout,
            default_timezone=cfg.timezone,
        )
    raise ValueError(f"Provider '{provider}' cannot be polled; use 'health-cal-sync serve' for webhook mode.")


def _parse_window(
    cfg: AppConfig,
    days: Optional[int],
    since_str: Optional[str],
    until_str: Optional[str],
) -> tuple[datetime, datetime]:
    tz = get_zoneinfo(cfg.timezone)
    now_local = datetime.now(tz)
    if until_str:
        if len(until_str) == 10:
            until = datetime.fromisoformat(until_str).replace(tzinfo=tz) + timedelta(days=1)
        else:
            until = parse_rfc3339(until_str, default_tz=cfg.timezone)
    else:
        until = now_local + timedelta(minutes=5)

    if since_str:
        if len(since_str) == 10:
            since = datetime.fromisoformat(since_str).replace(tzinfo=tz)
        else:
            since = parse_rfc3339(since_str, default_tz=cfg.timezone)
    else:
        lookback = days if days is not None else cfg.sync.lookback_days
        since = until - timedelta(days=max(1, lookback))
    return since, until


def _cmd_sync(cfg: AppConfig, args: argparse.Namespace) -> int:
    if args.provider:
        cfg.source.provider = args.provider
    if args.calendar_backend:
        cfg.calendars.backend = args.calendar_backend
    if args.export_path:
        cfg.source.health_connect_db.path = args.export_path
    if args.takeout_path:
        cfg.source.takeout.path = args.takeout_path
    if args.force_overlaps:
        cfg.sync.skip_existing_overlaps = False

    include_activities = not args.sleep_only
    include_sleep = not args.activities_only
    since, until = _parse_window(cfg, args.days, args.since, args.until)

    health_oauth = _build_health_oauth(cfg)
    workspace_oauth = _build_workspace_oauth(cfg)
    source = _build_source(cfg, health_oauth, workspace_oauth)
    sink = _build_sink(cfg, workspace_oauth)

    with StateStore(cfg.sync.state_db_path) as state:
        engine = SyncEngine(cfg, sink, state)
        stats = engine.sync_source(
            source=source,
            since=since,
            until=until,
            dry_run=args.dry_run,
            include_activities=include_activities,
            include_sleep=include_sleep,
        )

    if args.as_json:
        print(json.dumps(stats.to_dict(), indent=2))
    else:
        mode = "DRY RUN" if args.dry_run else "SYNC COMPLETE"
        print(
            f"[{mode}] provider={source.name} backend={sink.name} "
            f"window={since.date().isoformat()}..{until.date().isoformat()}"
        )
        print(
            f"  Fetched: {stats.fetched_activities} activities, {stats.fetched_sleep} sleep "
            f"(deduped={stats.deduplicated}, filtered={stats.filtered_out})"
        )
        if args.dry_run:
            print(
                f"  Planned: would_create={stats.would_create}, would_update={stats.would_update}, "
                f"unchanged={stats.skipped_unchanged}, overlaps={stats.skipped_overlap}"
            )
        else:
            print(
                f"  Applied: created={stats.created}, updated={stats.updated}, "
                f"unchanged={stats.skipped_unchanged}, overlaps={stats.skipped_overlap}, errors={stats.errors}"
            )
        for item in stats.items:
            if item.action.value in {"created", "updated", "would_create", "would_update", "skipped_overlap", "error"}:
                extra = f" ({item.detail})" if item.detail else ""
                print(f"  - [{item.action.value}] [{item.calendar_name}] {item.start} | {item.summary}{extra}")
    return 0 if stats.errors == 0 else 1


def _cmd_auth(cfg: AppConfig, args: argparse.Namespace) -> int:
    health_oauth = _build_health_oauth(cfg)
    workspace_oauth = _build_workspace_oauth(cfg)

    if args.auth_command == "login":
        all_scopes = (
            scopes_for_provider(cfg.source.provider, cfg.calendars.backend)
            if args.minimal_scopes
            else cfg.auth.scopes
        )
        health_scopes, workspace_scopes = split_scopes(all_scopes)
        do_health = args.target == "health" or (args.target == "all" and bool(health_scopes))
        do_calendar = args.target == "calendar" or (args.target == "all" and bool(workspace_scopes))

        if do_health:
            effective_health = health_scopes or [
                "https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly",
                "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
            ]
            print("Step: Authorizing Google Health API (isolated health-only token)...")
            token = health_oauth.run_interactive_login(
                scopes=effective_health,
                port=args.port,
                open_browser=not args.no_browser,
            )
            print(f"Saved Google Health OAuth token to {cfg.auth.health_token_path}")
            print(f"Refresh token present: {bool(token.refresh_token)}")
            if token.scope:
                print(f"Granted scopes: {token.scope}")
            try:
                gha = GoogleHealthApiSource(
                    token_provider=health_oauth,
                    config=cfg.source.google_health_api,
                    default_timezone=cfg.timezone,
                )
                ident = gha.get_identity()
                health_uid = ident.get("healthUserId") or ident.get("name") or "linked"
                print(f"Google Health profile verified: {health_uid}")
            except Exception as exc:
                print(f"Warning: could not verify Google Health profile yet ({exc})", file=sys.stderr)

        if do_calendar:
            effective_ws = workspace_scopes or ["https://www.googleapis.com/auth/calendar"]
            print("Step: Authorizing Google Calendar / Workspace API...")
            token = workspace_oauth.run_interactive_login(
                scopes=effective_ws,
                port=args.port,
                open_browser=not args.no_browser,
            )
            print(f"Saved Calendar/Workspace OAuth token to {cfg.auth.token_path}")
            print(f"Refresh token present: {bool(token.refresh_token)}")
            if token.scope:
                print(f"Granted scopes: {token.scope}")

        return 0

    if args.auth_command == "status":
        h_token = health_oauth.load_token()
        w_token = workspace_oauth.load_token()
        if h_token is None and w_token is None:
            print("Not authenticated. Run 'health-cal-sync auth login'.")
            return 1
        for label, path_str, tok in (
            ("Google Health token", cfg.auth.health_token_path, h_token),
            ("Calendar/Workspace token", cfg.auth.token_path, w_token),
        ):
            print(f"{label} ({path_str}):")
            if tok is None:
                print("  Not signed in")
                continue
            expires = datetime.fromtimestamp(tok.expires_at, tz=timezone.utc).isoformat()
            print(f"  Has refresh token: {bool(tok.refresh_token)}")
            print(f"  Access token expired: {tok.is_expired()}")
            print(f"  Access token expires at: {expires}")
            print(f"  Scopes: {tok.scope or '(unspecified)'}")
        return 0

    if args.auth_command == "export-secret":
        mgr = health_oauth if args.target == "health" else workspace_oauth
        token = mgr.load_token()
        if token is None:
            print(
                f"No {args.target} token stored. Run 'health-cal-sync auth login --target {args.target}' first.",
                file=sys.stderr,
            )
            return 1
        print(json.dumps(token.to_dict(), separators=(",", ":")))
        return 0

    return 1


def _cmd_init_config(args: argparse.Namespace) -> int:
    target = Path(args.output)
    if target.exists() and not args.force:
        print(f"Refusing to overwrite existing file '{target}'. Pass --force to overwrite.", file=sys.stderr)
        return 1
    cfg = AppConfig(timezone=args.timezone)
    cfg.source.provider = args.provider
    cfg.calendars.backend = args.calendar_backend
    cfg.calendars.activities = args.activities_cal
    cfg.calendars.sleep = args.sleep_cal
    cfg.auth.scopes = scopes_for_provider(args.provider, args.calendar_backend) or list(cfg.auth.scopes)
    write_default_config(target, cfg)
    print(f"Wrote configuration to {target}")
    return 0


def _cmd_calendars(cfg: AppConfig, args: argparse.Namespace) -> int:
    if args.calendar_backend:
        cfg.calendars.backend = args.calendar_backend
    workspace_oauth = _build_workspace_oauth(cfg)
    sink = _build_sink(cfg, workspace_oauth)
    calendars = sink.list_calendars()
    if args.as_json:
        print(
            json.dumps(
                [
                    {
                        "id": c.calendar_id,
                        "summary": c.summary,
                        "timeZone": c.time_zone,
                        "accessRole": c.access_role,
                        "primary": c.primary,
                    }
                    for c in calendars
                ],
                indent=2,
            )
        )
    else:
        for cal in calendars:
            flag = " [primary]" if cal.primary else ""
            print(f"- {cal.summary}{flag} ({cal.access_role}, {cal.time_zone}) -> {cal.calendar_id}")
    return 0


def _cmd_init_calendars(cfg: AppConfig, args: argparse.Namespace) -> int:
    if args.calendar_backend:
        cfg.calendars.backend = args.calendar_backend
    workspace_oauth = _build_workspace_oauth(cfg)
    sink = _build_sink(cfg, workspace_oauth)
    router = CalendarRouter(cfg.calendars, cfg.timezone, sink)
    ensured = router.ensure_configured_calendars()
    if args.as_json:
        print(
            json.dumps(
                {
                    target: {"id": info.calendar_id, "summary": info.summary, "timeZone": info.time_zone}
                    for target, info in ensured.items()
                },
                indent=2,
            )
        )
    else:
        for target, info in ensured.items():
            print(f"- {target} -> {info.summary} ({info.calendar_id})")
    return 0


def _cmd_inspect_export(args: argparse.Namespace) -> int:
    info = inspect_export_database(args.path)
    if args.as_json:
        print(json.dumps(info, indent=2))
    else:
        print(f"Export: {info['path']} ({info['table_count']} tables)")
        print(f"Apps: {', '.join(info['apps']) or '(none)'}")
        for table, count in info["counts"].items():
            print(f"  - {table}: {count}")
    return 0


def _cmd_status(cfg: AppConfig, args: argparse.Namespace) -> int:
    with StateStore(cfg.sync.state_db_path) as state:
        counts = state.count_events()
        runs = state.recent_runs(limit=args.limit)
    payload = {"state_db": cfg.sync.state_db_path, "synced_events": counts, "recent_runs": runs}
    if args.as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"State DB: {cfg.sync.state_db_path}")
        print(f"Synced events: {counts}")
        if not runs:
            print("No sync runs recorded yet.")
        for run in runs:
            tag = "dry-run" if run["dry_run"] else "live"
            st = run["stats"]
            print(
                f"  #{run['run_id']} [{tag}] {run['started_at']} provider={run['provider']} "
                f"created={st.get('created', 0)} updated={st.get('updated', 0)} "
                f"unchanged={st.get('skipped_unchanged', 0)}"
            )
    return 0


def _cmd_doctor(cfg: AppConfig, args: argparse.Namespace) -> int:
    if args.calendar_backend:
        cfg.calendars.backend = args.calendar_backend
    checks: list[dict[str, Any]] = []
    checks.append(
        {
            "check": "python",
            "ok": True,
            "detail": sys.version.split()[0],
        }
    )
    checks.append(
        {
            "check": "config",
            "ok": True,
            "detail": f"provider={cfg.source.provider}, backend={cfg.calendars.backend}, timezone={cfg.timezone}",
        }
    )

    health_oauth = _build_health_oauth(cfg)
    workspace_oauth = _build_workspace_oauth(cfg)
    needs_health_oauth = cfg.source.provider == "google_health_api"
    needs_workspace_oauth = cfg.source.provider == "google_drive_hc" or cfg.calendars.backend == "google_calendar_api"
    if needs_health_oauth or needs_workspace_oauth:
        try:
            creds = load_client_credentials(Path(cfg.auth.client_secrets_path))
            checks.append({"check": "oauth_client_secrets", "ok": True, "detail": f"client_id={creds.client_id[:16]}..."})
        except AuthError as exc:
            checks.append({"check": "oauth_client_secrets", "ok": False, "detail": str(exc)})

    if needs_health_oauth:
        h_token = health_oauth.load_token()
        if h_token is None:
            checks.append(
                {
                    "check": "health_oauth_token",
                    "ok": False,
                    "detail": "Not signed in (run 'health-cal-sync auth login --target health')",
                }
            )
        else:
            granted = h_token.scope.split() if h_token.scope else []
            non_health = [s for s in granted if not is_health_scope(s)]
            if non_health:
                checks.append(
                    {
                        "check": "health_oauth_token",
                        "ok": False,
                        "detail": (
                            f"Token contains non-health scopes ({', '.join(non_health)}); "
                            "re-run 'health-cal-sync auth login --target health'"
                        ),
                    }
                )
            else:
                checks.append(
                    {
                        "check": "health_oauth_token",
                        "ok": bool(h_token.refresh_token or not h_token.is_expired()),
                        "detail": f"refresh_token={bool(h_token.refresh_token)}, expired={h_token.is_expired()}",
                    }
                )
            try:
                gha = GoogleHealthApiSource(
                    token_provider=health_oauth,
                    config=cfg.source.google_health_api,
                    default_timezone=cfg.timezone,
                )
                ident = gha.get_identity()
                health_uid = ident.get("healthUserId") or ident.get("name") or "linked"
                checks.append({"check": "google_health_identity", "ok": True, "detail": f"Linked ({health_uid})"})
            except Exception as exc:
                checks.append({"check": "google_health_identity", "ok": False, "detail": str(exc)})

    if needs_workspace_oauth:
        w_token = workspace_oauth.load_token()
        if w_token is None:
            checks.append(
                {
                    "check": "calendar_oauth_token",
                    "ok": False,
                    "detail": "Not signed in (run 'health-cal-sync auth login --target calendar')",
                }
            )
        else:
            checks.append(
                {
                    "check": "calendar_oauth_token",
                    "ok": bool(w_token.refresh_token or not w_token.is_expired()),
                    "detail": f"refresh_token={bool(w_token.refresh_token)}, expired={w_token.is_expired()}",
                }
            )

    if cfg.source.provider == "health_connect_db":
        exists = Path(cfg.source.health_connect_db.path).exists()
        checks.append(
            {
                "check": "health_connect_export",
                "ok": exists,
                "detail": cfg.source.health_connect_db.path,
            }
        )
    elif cfg.source.provider == "takeout":
        exists = Path(cfg.source.takeout.path).exists()
        checks.append({"check": "takeout_path", "ok": exists, "detail": cfg.source.takeout.path})

    try:
        sink = _build_sink(cfg, workspace_oauth)
        calendars = sink.list_calendars()
        checks.append(
            {
                "check": "calendar_connectivity",
                "ok": True,
                "detail": f"Connected via {sink.name}; {len(calendars)} calendars visible",
            }
        )
    except Exception as exc:
        checks.append({"check": "calendar_connectivity", "ok": False, "detail": str(exc)})

    all_ok = all(item["ok"] for item in checks)
    if args.as_json:
        print(json.dumps({"ok": all_ok, "checks": checks}, indent=2))
    else:
        for item in checks:
            mark = "OK" if item["ok"] else "FAIL"
            print(f"[{mark}] {item['check']}: {item['detail']}")
    return 0 if all_ok else 1


def _cmd_serve(cfg: AppConfig, args: argparse.Namespace) -> int:
    if args.calendar_backend:
        cfg.calendars.backend = args.calendar_backend
    host = args.host or cfg.source.webhook.host
    port = args.port or cfg.source.webhook.port
    secret = os.environ.get(cfg.source.webhook.secret_env)

    workspace_oauth = _build_workspace_oauth(cfg)
    sink = _build_sink(cfg, workspace_oauth)

    with StateStore(cfg.sync.state_db_path) as state:
        engine = SyncEngine(cfg, sink, state)
        server = WebhookServer(
            host=host,
            port=port,
            sync_callback=lambda records: engine.sync_records(records, dry_run=args.dry_run),
            default_timezone=cfg.timezone,
            secret=secret,
        )
        server.build_server()
        bound_host, bound_port = server.server_address
        auth_state = "enabled" if secret else "disabled (set env var for auth)"
        print(f"Listening on http://{bound_host}:{bound_port}/webhook (auth: {auth_state})")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("Shutting down webhook server.")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init-config":
            return _cmd_init_config(args)
        if args.command == "inspect-export":
            return _cmd_inspect_export(args)

        cfg = load_config(args.config)
        if args.command == "sync":
            return _cmd_sync(cfg, args)
        if args.command == "auth":
            return _cmd_auth(cfg, args)
        if args.command == "calendars":
            return _cmd_calendars(cfg, args)
        if args.command == "init-calendars":
            return _cmd_init_calendars(cfg, args)
        if args.command == "status":
            return _cmd_status(cfg, args)
        if args.command == "doctor":
            return _cmd_doctor(cfg, args)
        if args.command == "serve":
            return _cmd_serve(cfg, args)
        parser.error(f"Unknown command: {args.command}")
        return 2
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
