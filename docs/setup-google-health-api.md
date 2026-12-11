# Setup Guide: Google Health API v4 (`google_health_api`)

This pathway pulls activities (`exercise`) and sleep (`sleep`) directly from Google's cloud REST API (`https://health.googleapis.com/v4/`) using the reconciled multi-source stream (`:reconcile`).

Use this pathway if your data syncs to Google's cloud via **Pixel Watch**, **Fitbit**, or the **Google Health** app.

---

## 1. Create a Dedicated Google Cloud Project

Do **not** reuse a production GCP project that powers other apps; enabling the Google Health API inside an existing production project can pull that project into restricted-scope reviews.

1. Open [Google Cloud Console](https://console.cloud.google.com/).
2. Create a brand-new project (e.g., `health-calendar-personal`).
3. Enable both APIs under **APIs & Services -> Library**:
   - **Google Health API** (`health.googleapis.com`)
   - **Google Calendar API** (`calendar-json.googleapis.com`)

---

## 2. Configure the OAuth Consent Screen (Avoiding the 7-Day Token Expiry)

1. Go to **APIs & Services -> OAuth consent screen** (or **Google Auth Platform -> Audience**).
2. Choose **Personal** user type if offered (restricts access strictly to your own account without testing expiry).
3. If only **External** is available:
   - Fill in App name (`health-cal-sync`), Support email, and Developer contact email.
   - Add scopes:
     - `https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly`
     - `https://www.googleapis.com/auth/googlehealth.sleep.readonly`
     - `https://www.googleapis.com/auth/calendar`
   - Add your personal `@gmail.com` address under **Test users** (consumer health data requires a personal Google Account, not a Workspace account).
   - **Important (7-day refresh token expiration):** In Google Cloud *Testing* mode, OAuth refresh tokens expire after **7 days**. For unattended long-term personal automation, click **Publish App** to move the consent screen to **In production** (for personal single-user use, you do not need to submit for Google verification; you simply click through the *Advanced -> Continue* unverified-app prompt once when authorizing your own account). If you switch to production after already logging in, run `auth login` again to mint a non-expiring refresh token.

---

## 3. Create Desktop OAuth Client Credentials

1. Go to **APIs & Services -> Credentials -> Create Credentials -> OAuth client ID**.
2. Application type: **Desktop app** (name it `health-cal-sync-cli`).
3. Download the JSON file and save it to:

```text
secrets/client_secret.json
```

(`secrets/` is gitignored.)

---

## 4. Configure and Authorize

```bash
PYTHONPATH=src python3 -m health_cal_sync init-config \
  --provider google_health_api \
  --timezone Europe/London \
  --activities-cal Activities \
  --sleep-cal Sleep

PYTHONPATH=src python3 -m health_cal_sync auth login --minimal-scopes
```

A browser window opens on `http://127.0.0.1:<port>/callback` using PKCE (`S256`). Once approved, `secrets/token.json` is saved with `0600` permissions.

---

## 5. Verify & Sync

```bash
PYTHONPATH=src python3 -m health_cal_sync doctor
PYTHONPATH=src python3 -m health_cal_sync sync --days 14 --dry-run
PYTHONPATH=src python3 -m health_cal_sync sync --days 14
```

### API Implementation Notes
- Uses `GET /v4/users/me/dataTypes/exercise/dataPoints:reconcile` filtered by `exercise.interval.start_time` (`pageSize=25`).
- Uses `GET /v4/users/me/dataTypes/sleep/dataPoints:reconcile` filtered strictly by `sleep.interval.end_time` (per Google Health API v4 rules, filtering sleep by `start_time` returns HTTP 400).
- Defaults to `dataSourceFamily = users/me/dataSourceFamilies/all-sources` (merges wearables, phone, manual logs, and synced Health Connect records). You can narrow this to `users/me/dataSourceFamilies/google-wearables` or `users/me/dataSourceFamilies/google-sources` in `config.json`.
