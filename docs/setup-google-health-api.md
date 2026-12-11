# Setup Guide: Google Health API v4 (`google_health_api`)

This pathway pulls activities (`exercise`) and sleep (`sleep`) directly from Google's cloud REST API (`https://health.googleapis.com/v4/`) using the reconciled multi-source stream (`:reconcile`).

Use this pathway if your data syncs to Google's cloud via **Pixel Watch**, **Fitbit**, or the **Google Health** app.

---

## 0. Prerequisite: Link Your Google Account to Google Health

Before completing OAuth consent, your Google Account must be linked to a Google Health profile (otherwise `users/me/identity` and data endpoints return HTTP 400 `ACCOUNT_NOT_LINKED`):

1. Install and open the **Google Health** mobile app (Play Store / App Store).
2. Tap **Sign in with Google** with your personal `@gmail.com` account and complete profile creation or Fitbit account migration.

See the official guide: [Set up Google Cloud and OAuth](https://developers.google.com/health/setup).

---

## 1. Create a Dedicated Google Cloud Project

Do **not** reuse a production GCP project that powers other apps; enabling the Google Health API inside an existing production project can pull that project into restricted-scope reviews.

1. Open [Google Cloud Console](https://console.cloud.google.com/).
2. Create a brand-new project (e.g., `health-calendar-personal`).
3. Enable both APIs under **APIs & Services -> Library**:
   - **Google Health API** (`health.googleapis.com`)
   - **Google Calendar API** (`calendar-json.googleapis.com`)

---

## 2. Configure the OAuth Consent Screen (Audience = External)

1. Go to **Google Auth Platform -> Overview / Audience** (or **APIs & Services -> OAuth consent screen**).
2. Under **Audience**, select **External** (do **not** choose *Internal*—*Internal* is only for Google Workspace organizations and cannot authorize personal `@gmail.com` accounts).
3. Fill in App name (`health-cal-sync`), Support email, and Developer contact email.
4. Go to **Google Auth Platform -> Data Access** (`https://console.developers.google.com/auth/scopes`), click **Add or remove scopes**, add:
   - `https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly`
   - `https://www.googleapis.com/auth/googlehealth.sleep.readonly`
   - `https://www.googleapis.com/auth/calendar`
   then click **Update** -> **Save**.
5. Go to **Google Auth Platform -> Audience** (`https://console.developers.google.com/auth/audience`):
   - Under **Test users**, click **+ Add users**, add your personal `@gmail.com` address, and click **Save**.
   - **Avoiding the 7-day refresh token expiration:** While Publishing status is *Testing*, refresh tokens expire every **7 days**. Once your first test sync works, click **Publish app** on the **Audience** page to move it to **In production**. For personal single-user use (under the 100-user unverified cap), you do **not** need to submit for Google OAuth verification—you simply click *Advanced -> Continue* on the unverified-app screen once when authorizing your own account. If you switch to production after already logging in, run `auth login` once more to mint a non-expiring refresh token.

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

A browser window opens twice (using the same `secrets/client_secret.json`) because Google Health API enforces strict OAuth scope isolation (`DISALLOWED_OAUTH_SCOPES` if a token mixes `googlehealth.*` scopes with Calendar/Drive):

1. First prompt: authorizes **Google Health** only -> saved to `secrets/health_token.json` and verified via `GET https://health.googleapis.com/v4/users/me/identity`.
2. Second prompt: authorizes **Google Calendar** -> saved to `secrets/token.json`.

You can also authorize either token individually with `--target health` or `--target calendar`.

---

## 5. Verify & Sync

```bash
PYTHONPATH=src python3 -m health_cal_sync doctor
PYTHONPATH=src python3 -m health_cal_sync sync --days 14 --dry-run
PYTHONPATH=src python3 -m health_cal_sync sync --days 14
```

### API Implementation Notes (Official v4 Spec)
- **Exercises**: Uses `GET /v4/users/me/dataTypes/exercise/dataPoints:reconcile` filtered by `exercise.interval.civil_start_time` (`YYYY-MM-DDTHH:MM:SS`, `pageSize=25`), per [Filter data](https://developers.google.com/health/filters) and [Workouts guide](https://developers.google.com/health/data-types/workouts).
- **Sleep**: Uses `GET /v4/users/me/dataTypes/sleep/dataPoints:reconcile` filtered strictly by `sleep.interval.end_time` (`pageSize=25`), per [Sleep guide](https://developers.google.com/health/data-types/sleep) (filtering sleep by `start_time` returns HTTP 400).
- **Data source families**: Defaults to `users/me/dataSourceFamilies/all-sources` (merges wearables, phone, manual logs, and synced Health Connect records). You can narrow this to `users/me/dataSourceFamilies/google-wearables` or `users/me/dataSourceFamilies/google-sources` in `config.json` (see [Reconcile reference](https://developers.google.com/health/reference/rest/v4/users.dataTypes.dataPoints/reconcile)).
- **Rate limits & retries**: Uses exponential backoff with jitter on `429`, `503`, and `504` responses per [Rate limits](https://developers.google.com/health/rate-limits).

