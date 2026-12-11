# Setup Guide: Android Health Connect Scheduled Export (`google_drive_hc` / `health_connect_db`)

Use this pathway if your activities and sleep live in **Android Health Connect** (from Samsung Health, Garmin, Strava, Mi Fitness, Sleep as Android, Oura, Google Fit, Pixel phone sensors, etc.) — or if you want a **zero-third-party-phone-app** workflow that does **not** require restricted Google Health API scopes.

Android 14+ includes a native **Scheduled Export** inside Health Connect that automatically uploads a ZIP archive (`health_connect_export.zip` containing SQLite `health_connect_export.db`) to your Google Drive every day.

---

## 1. Enable Scheduled Export on Your Android Phone (30 seconds)

1. Open **Settings -> Security & privacy -> Privacy -> Health Connect** (or open the **Health Connect** app).
2. Tap **Manage data -> Backup and restore -> Scheduled export**.
3. Turn **Scheduled export** ON.
4. Set frequency to **Daily**.
5. Choose **Google Drive** as the export destination and pick your personal Google account.
6. Trigger an initial export (or wait for the first automatic run) so `health_connect_export.zip` appears in your Google Drive.

---

## 2. Option A — Automatic Pull from Google Drive (`google_drive_hc`)

### Google Cloud Setup (Drive + Calendar only)
1. Create a Google Cloud project at [Google Cloud Console](https://console.cloud.google.com/).
2. Enable:
   - **Google Drive API** (`drive.googleapis.com`)
   - **Google Calendar API** (`calendar-json.googleapis.com`)
3. Configure OAuth consent screen (**Audience: External**, add your `@gmail.com` as a Test user, and click **Publish app** to move to **In production** once working so refresh tokens don't expire every 7 days) with scopes:
   - `https://www.googleapis.com/auth/drive.readonly`
   - `https://www.googleapis.com/auth/calendar`
4. Create a **Desktop app** OAuth client ID and save it to `secrets/client_secret.json`.

### Initialize, Login, and Sync

```bash
PYTHONPATH=src python3 -m health_cal_sync init-config \
  --provider google_drive_hc \
  --timezone Europe/London \
  --activities-cal Activities \
  --sleep-cal Sleep

PYTHONPATH=src python3 -m health_cal_sync auth login --minimal-scopes
PYTHONPATH=src python3 -m health_cal_sync sync --days 30 --dry-run
PYTHONPATH=src python3 -m health_cal_sync sync --days 30
```

If your export file has a custom name or sits in a specific Drive folder, set `source.google_drive_hc.file_name` and `source.google_drive_hc.folder_id` in `config.json`.

---

## 3. Option B — Local File Sync (`health_connect_db`)

If you sync `health_connect_export.zip` locally (via Google Drive for Desktop, Syncthing, or manual download) — and optionally want to write using the local `gcalendar` CLI with **zero** GCP project setup:

```bash
PYTHONPATH=src python3 -m health_cal_sync inspect-export /path/to/health_connect_export.zip

PYTHONPATH=src python3 -m health_cal_sync sync \
  --provider health_connect_db \
  --export-path /path/to/health_connect_export.zip \
  --calendar-backend gcalendar_cli \
  --days 30 \
  --dry-run
```

### What `health_connect_db` Extracts
- `exercise_session_record_table` mapped with the full AOSP `ExerciseSessionType` enum (`0..61`), enriched automatically with overlapping:
  - `distance_record_table`
  - `active_calories_burned_record_table` / `total_calories_burned_record_table`
  - `steps_record_table`
  - `heart_rate_record_table` + `heart_rate_record_series_table`
  - `application_info_table` (origin app name)
- `sleep_session_record_table` joined with `sleep_stages_table` (`StageType` `0..7`: Deep, Light, REM, Awake, Out of Bed) to calculate stage totals, sleep efficiency, and a Unicode hypnogram bar.
