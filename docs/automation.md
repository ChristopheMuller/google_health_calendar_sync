# Automation Guide

`health-cal-sync` is completely idempotent: Google Calendar stores `healthSyncKey` and `healthSyncHash` in each event's `extendedProperties.private`, so running it repeatedly—even on ephemeral cloud machines without `state.db`—will never create duplicates and will cleanly update changed sessions.

---

## Option 1: GitHub Actions (Recommended — Free Cloud Cron Every 3 Hours)

Works with both `google_health_api` and `google_drive_hc`.

1. Authorize locally once:
   ```bash
   PYTHONPATH=src python3 -m health_cal_sync auth login --minimal-scopes
   ```
2. Export your token JSONs:
   ```bash
   PYTHONPATH=src python3 -m health_cal_sync auth export-secret --target calendar
   PYTHONPATH=src python3 -m health_cal_sync auth export-secret --target health
   ```
3. Push this repository to a **private** GitHub repository.
4. In GitHub **Settings -> Secrets and variables -> Actions**:
   - Add **Repository secrets**:
     - `GOOGLE_CLIENT_ID` (from `secrets/client_secret.json`)
     - `GOOGLE_CLIENT_SECRET` (from `secrets/client_secret.json`)
     - `GOOGLE_TOKEN_JSON` (output of `auth export-secret --target calendar`)
     - `GOOGLE_HEALTH_TOKEN_JSON` (output of `auth export-secret --target health`, required for `google_health_api`)
   - Add **Repository variables**:
     - `ENABLE_SCHEDULED_SYNC`: `true` *(required to activate the 3-hour cron; keeps forks and public repos from failing without secrets)*
     - `HEALTH_CAL_PROVIDER`: `google_health_api` or `google_drive_hc`
     - `HEALTH_CAL_TIMEZONE`: e.g. `Europe/London`
     - `HEALTH_CAL_ACTIVITIES_CALENDAR`: calendar name or exact ID (e.g. `Activities`)
     - `HEALTH_CAL_SLEEP_CALENDAR`: calendar name or exact ID (e.g. `Sleep`)
     - `HEALTH_CAL_ACTIVITY_OVERRIDES`: optional JSON map, e.g. `{"running":"Running"}`
5. Trigger **Actions -> Sync Health Data to Google Calendar -> Run workflow** with `dry_run = true` first to verify, then let the built-in `15 */3 * * *` cron run automatically.

### Keeping Code Public + Logs Private (Two-Repo Pattern)

Never run scheduled syncs with personal tokens inside a **public** repository (GitHub Actions logs on public repos are publicly readable). Instead, keep this code repository public (leave `ENABLE_SCHEDULED_SYNC` unset and store no secrets in it), and create a tiny **private** runner repository containing only `.github/workflows/sync.yml` checking out this public repo (`repository: <owner>/health_calendar_automatization`) with your 4 secrets.

---

## Option 2: macOS Background Sync (`launchd`)

Runs automatically on your Mac every hour (`INTERVAL_SECONDS=3600`):

```bash
bash scripts/install_launchd.sh
```

Custom interval (e.g. every 30 minutes):

```bash
INTERVAL_SECONDS=1800 bash scripts/install_launchd.sh
```

Check logs:

```bash
tail -f logs/launchd.out.log logs/launchd.err.log
```

Uninstall:

```bash
launchctl bootout "gui/$(id -u)/com.healthcalsync.agent"
rm -f "$HOME/Library/LaunchAgents/com.healthcalsync.agent.plist"
```

---

## Option 3: Linux `cron`

```cron
15 * * * * /path/to/health_calendar_automatization/scripts/run_sync.sh >> /path/to/health_calendar_automatization/logs/cron.log 2>&1
```
