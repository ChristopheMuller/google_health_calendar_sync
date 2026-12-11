# Setup Guide: Real-Time Webhook Bridge & Historical Takeout Backfill

## 1. Historical Backfill from Google Takeout (`takeout`)

To backfill months or years of legacy **Google Fit**, **Fitbit**, or **Health Connect** history:

1. Go to [Google Takeout](https://takeout.google.com/).
2. Select **Fit**, **Fitbit**, and/or **Health Connect** and export as a `.zip` archive.
3. Point `health-cal-sync` directly at the downloaded `.zip` or extracted folder:

```bash
PYTHONPATH=src python3 -m health_cal_sync sync \
  --provider takeout \
  --takeout-path ~/Downloads/takeout-export.zip \
  --since 2025-01-01 \
  --until 2026-12-31 \
  --dry-run
```

Remove `--dry-run` once the preview looks right.

Supported formats inside Takeout archives:
- `Takeout/Fitbit/Global Export Data/exercise-*.json`
- `Takeout/Fitbit/Global Export Data/sleep-*.json`
- `Takeout/Fit/All Sessions/*.json` (automatically separates workout sessions from Google Fit sleep activity codes `72`, `109`, `110`, `111`, `112`)
- Any embedded `health_connect_export.db` or `health_connect_export.zip`

---

## 2. Real-Time Push from Android (`serve` Webhook Receiver)

If you want workouts and sleep pushed immediately from your Android phone via open-source Health Connect bridges (`health-connect-webhook`, `HCGateway`, Tasker, or MacroDroid):

1. Set a shared secret:

```bash
export HEALTH_CAL_WEBHOOK_SECRET="replace-with-a-long-random-secret"
```

2. Start the webhook server:

```bash
PYTHONPATH=src python3 -m health_cal_sync serve --host 127.0.0.1 --port 8787
```

3. Expose it securely to your phone (e.g., via Tailscale Funnel, Cloudflare Tunnel, or reverse proxy over TLS) and point your Android bridge to `POST /webhook/health-connect` with header:

```http
Authorization: Bearer <HEALTH_CAL_WEBHOOK_SECRET>
Content-Type: application/json
```

### Example Webhook Payload

```json
{
  "exercises": [
    {
      "id": "hc-run-2026-12-11",
      "exerciseType": "RUNNING",
      "title": "Morning Run",
      "startTime": "2026-12-11T07:15:00+00:00",
      "endTime": "2026-12-11T07:57:00+00:00",
      "distanceMeters": 8420,
      "caloriesKcal": 540,
      "averageHeartRate": 154
    }
  ],
  "sleep": [
    {
      "id": "hc-sleep-2026-12-11",
      "startTime": "2026-12-10T23:10:00+00:00",
      "endTime": "2026-12-11T06:55:00+00:00",
      "stages": [
        { "stage": "LIGHT", "startTime": "2026-12-10T23:10:00+00:00", "endTime": "2026-12-11T01:30:00+00:00" },
        { "stage": "DEEP", "startTime": "2026-12-11T01:30:00+00:00", "endTime": "2026-12-11T03:00:00+00:00" },
        { "stage": "REM", "startTime": "2026-12-11T03:00:00+00:00", "endTime": "2026-12-11T05:00:00+00:00" },
        { "stage": "LIGHT", "startTime": "2026-12-11T05:00:00+00:00", "endTime": "2026-12-11T06:55:00+00:00" }
      ]
    }
  ]
}
```

The endpoint also natively accepts Google Health API v4 `{"dataPoints": [...]}` JSON payloads and flat single-record objects.
