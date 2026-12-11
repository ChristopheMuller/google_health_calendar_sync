# health-cal-sync

Automated, idempotent synchronization of **Google Health / Health Connect / Fitbit / Google Fit** physical activities (walking, running, cycling, swimming, workouts, ...) and **sleep sessions** (with sleep stage breakdowns & hypnograms) to dedicated **Google Calendar** calendars.

Zero third-party runtime dependencies (pure Python 3.9+ standard library).

---

## Why Multiple Sync Pathways?

Google phased out the legacy Google Fit REST API and Fitbit Web API in favor of two distinct systems:

1. **Google Health API v4 (`health.googleapis.com/v4`)** — cloud REST API covering Pixel Watch, Fitbit devices, Google Health app, and cloud-synced Health Connect streams.
2. **Android Health Connect** — strictly **on-device** Android database used by Samsung Health, Garmin, Strava, Mi Fitness, Sleep as Android, Oura, Google Fit, etc., with a built-in native **Scheduled Export to Google Drive** (`health_connect_export.zip` containing SQLite `health_connect_export.db`).

`health-cal-sync` implements **every viable ingestion pathway** so you can pick whichever matches where your health data lives:

| Pathway (`source.provider`) | Best For | Phone App Needed? | Setup Guide |
| :--- | :--- | :--- | :--- |
| **`google_health_api`** *(Recommended if using Pixel Watch / Fitbit / Google Health cloud)* | Direct cloud-to-cloud sync via Google Health API v4 `:reconcile` (`exercise` + `sleep`). | None | [docs/setup-google-health-api.md](docs/setup-google-health-api.md) |
| **`google_drive_hc`** *(Recommended for general Android Health Connect)* | Auto-pulls Android's native daily Health Connect Scheduled Export (`health_connect_export.zip`) from Google Drive and parses `health_connect_export.db`. | Built into Android 14+ (no third-party app) | [docs/setup-health-connect-drive.md](docs/setup-health-connect-drive.md) |
| **`health_connect_db`** | Sync directly from a local `health_connect_export.zip` or `health_connect_export.db` (e.g. Syncthing / Drive Desktop / manual backup). | Built into Android 14+ | [docs/setup-health-connect-drive.md](docs/setup-health-connect-drive.md) |
| **`takeout`** | Full historical backfill from Google Takeout (Fitbit Global Export JSON, Google Fit All Sessions JSON, or Health Connect exports). | None | [docs/setup-webhook-and-takeout.md](docs/setup-webhook-and-takeout.md) |
| **`webhook`** (`serve` command) | Near real-time push from Android bridges (`health-connect-webhook`, `HCGateway`, Tasker, MacroDroid). | Companion bridge app | [docs/setup-webhook-and-takeout.md](docs/setup-webhook-and-takeout.md) |

---

## Key Features

- **Per-Category Calendar Routing**: Route sleep to a dedicated `Sleep` calendar, activities to an `Activities` calendar, and optionally override individual sports (e.g., `running -> Running`, `biking -> Cycling`) by calendar name or exact Calendar ID.
- **Stateless + Local Idempotency**: Writes a deterministic `healthSyncKey` and `healthSyncHash` into Google Calendar `extendedProperties.private` (plus a local `state.db` cache). Safe to run hourly on stateless GitHub Actions runners without ever creating duplicates.
- **Pre-Existing Calendar Overlap Protection**: Optionally detects pre-existing non-managed events (e.g. legacy Sleep as Android or IFTTT events) and skips overlapping entries so you can adopt existing calendars cleanly.
- **Rich Event Formatting**:
  - **Activities**: `🏃 Run · 8.63 km · 42m` with duration, active duration, distance, average pace or speed, calories, steps, average HR, elevation gain, and origin app.
  - **Sleep**: `😴 Sleep · 7h 45m` (and `💤 Nap · 45m`) with time in bed, time asleep, sleep efficiency, Deep / REM / Light / Awake breakdown, and a Unicode hypnogram bar (`▁Deep ▂Light ▃REM ▅Awake`).
  - Defaults to `transparency: "transparent"` (Free) and disables popup reminders so past workouts/sleep never spam notifications or block meeting availability.
- **Two Calendar Sinks**:
  - `google_calendar_api` (default): Direct Google Calendar API v3 with auto-creation of missing calendars and full `extendedProperties` support.
  - `gcalendar_cli`: Uses an already-authenticated `gcalendar` CLI binary for local/agent runs without separate Calendar OAuth setup.

---

## Quickstart

### 1. Create a local config

```bash
PYTHONPATH=src python3 -m health_cal_sync init-config \
  --provider google_health_api \
  --timezone Europe/London \
  --activities-cal Activities \
  --sleep-cal Sleep
```

Or copy and edit `config.example.json` to `config.json` (gitignored):

```bash
cp config.example.json config.json
```

### 2. Configure Google OAuth credentials

Follow either:
- [docs/setup-google-health-api.md](docs/setup-google-health-api.md) (for `google_health_api` + Google Calendar)
- [docs/setup-health-connect-drive.md](docs/setup-health-connect-drive.md) (for `google_drive_hc` + Google Calendar — no restricted Health API scopes needed)

Place your downloaded OAuth credentials at `secrets/client_secret.json`, then authenticate:

```bash
PYTHONPATH=src python3 -m health_cal_sync auth login --minimal-scopes
```

### 3. Verify setup & preview with `--dry-run`

```bash
PYTHONPATH=src python3 -m health_cal_sync doctor
PYTHONPATH=src python3 -m health_cal_sync calendars
PYTHONPATH=src python3 -m health_cal_sync sync --days 14 --dry-run
```

### 4. Run live sync

```bash
PYTHONPATH=src python3 -m health_cal_sync init-calendars
PYTHONPATH=src python3 -m health_cal_sync sync --days 14
```

### 5. Automate (GitHub Actions / macOS `launchd` / cron)

See [docs/automation.md](docs/automation.md) for zero-maintenance scheduled syncing via:
- GitHub Actions (`.github/workflows/sync.yml`, runs every 3 hours for free)
- macOS `launchd` (`bash scripts/install_launchd.sh`, runs hourly in the background)

---

## CLI Reference

```bash
PYTHONPATH=src python3 -m health_cal_sync <command>
```

Or install as a CLI (`pip install -e .` or `uv tool install -e .`) and invoke `health-cal-sync <command>`:

| Command | Description |
| :--- | :--- |
| `init-config` | Generate a local `config.json` |
| `auth login [--minimal-scopes] [--no-browser]` | Run PKCE OAuth 2.0 flow and store `secrets/token.json` |
| `auth status` | Show token expiration, refresh token status, and scopes |
| `auth export-secret` | Output compact token JSON for `GOOGLE_TOKEN_JSON` CI secret |
| `calendars [--calendar-backend ...]` | List Google Calendars with IDs, roles, and timezones |
| `init-calendars` | Auto-create any missing target calendars configured in `config.json` |
| `sync [--provider ...] [--days N] [--since ...] [--until ...] [--dry-run] [--json]` | Run an idempotent sync pass |
| `inspect-export <file.zip\|file.db>` | Inspect tables, record counts, and source apps inside a Health Connect export |
| `serve [--host ...] [--port ...]` | Start the real-time webhook HTTP server (`POST /webhook`, `GET /healthz`) |
| `status` | Inspect local `state.db` synced counts and recent run history |
| `doctor` | Validate config, OAuth credentials, token state, and calendar connectivity |

---

## Calendar Routing Configuration

In `config.json`, `calendars` accepts either human-readable **calendar names** (resolved case-insensitively, and auto-created if `auto_create_missing: true`) or exact **Calendar IDs** (`...@group.calendar.google.com`):

```json
"calendars": {
  "backend": "google_calendar_api",
  "activities": "Activities",
  "sleep": "Sleep",
  "activity_overrides": {
    "running": "Running",
    "biking": "Cycling"
  },
  "auto_create_missing": true
}
```

- Any activity whose canonical type (or prefix, e.g. `running_treadmill -> running`) matches `activity_overrides` goes to that calendar; all other activities go to `calendars.activities`.
- All sleep sessions (and naps, if `sync.include_naps: true`) go to `calendars.sleep`.

---

## Development & Tests

```bash
make test
```

Or directly:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```
