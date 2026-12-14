# Google Cloud & YouTube OAuth 2.0 Setup Guide (`Retina-Study-Library`)

Follow these steps once to configure YouTube Data API v3 access for the automated GitHub Actions pipeline.

## 1. Create the Google Cloud Project
1. Open [Google Cloud Console](https://console.cloud.google.com/).
2. Click the project selector and create a new project named **`Retina-Study-Library`**.
3. Ensure **`Retina-Study-Library`** is selected as the active project.

## 2. Enable YouTube Data API v3
1. Navigate to **APIs & Services → Library**.
2. Search for **YouTube Data API v3**.
3. Click **Enable**.
4. Open **APIs & Services → Enabled APIs & services → YouTube Data API v3 → Quotas & System Limits** to inspect your project's actual daily quota allocation in units (and note that YouTube API quotas reset daily at midnight Pacific Time).
5. Optionally set GitHub Actions variable `YOUTUBE_DAILY_QUOTA_UNITS` to match your Google Cloud Console allocation so the Quota Manager pauses before hitting errors.

## 3. Configure the OAuth Consent Screen
1. Go to **APIs & Services → OAuth consent screen** (or **Google Auth platform → Branding / Audience**).
2. Choose **External** (or **Internal** if using Google Workspace).
3. Fill in:
   - App name: `Retina-Study-Library`
   - User support email & Developer contact email: your Google account email.
4. Under **Scopes**, add:
   - `https://www.googleapis.com/auth/youtube.upload`
5. Under **Test users** (while publishing status is *Testing*), add the Google account email that owns your target YouTube channel.
   > Note: Refresh tokens issued while an app is in *Testing* mode expire after 7 days unless you publish the OAuth app to *Production* (or re-authorize weekly).

## 4. Create an OAuth 2.0 Client
1. Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**.
2. Choose **Desktop app** (recommended for `scripts/generate_refresh_token.py`), or **Web application** if you prefer a web redirect callback.
   - If using **Desktop app**, name it `Retina-Study-Library-Uploader`.
   - If using **Web application**, add Authorized redirect URI `http://localhost:8085/`.
3. Download the JSON file (`client_secret_*.json`) to a secure local folder outside the git repository. **Never commit this file.**

## 5. Generate the Refresh Token Securely
Run the included helper once on your local computer (only needed during initial setup):

```bash
pip install google-auth-oauthlib
python scripts/generate_refresh_token.py --client-secrets /path/to/client_secret.json
```

1. Sign in with the Google account that owns your target YouTube channel.
2. Approve the `https://www.googleapis.com/auth/youtube.upload` permission.
3. Copy the printed `GOOGLE_REFRESH_TOKEN` and `GOOGLE_TOKEN_URI` (`https://oauth2.googleapis.com/token`).
4. Delete the downloaded `client_secret.json` or keep it outside the repository.

## 6. Save Credentials in GitHub Actions Secrets
In your GitHub repository, open **Settings → Secrets and variables → Actions → New repository secret** and add:

| Secret Name | Purpose |
|---|---|
| `GOOGLE_CLIENT_ID` | OAuth Client ID from Step 4 |
| `GOOGLE_CLIENT_SECRET` | OAuth Client Secret from Step 4 |
| `GOOGLE_REFRESH_TOKEN` | Refresh token from Step 5 |
| `GOOGLE_TOKEN_URI` | `https://oauth2.googleapis.com/token` |
| `YOUTUBE_PRIVACY_STATUS` | `private` (recommended default), `unlisted`, or `public` |
| `LSM_BASE_URL` | Base HTTPS URL of your authorized LSM |
| `LSM_SESSION_SECRET` | Optional bearer token if your authorized LSM API requires it |
| `SOURCE_ALLOWED_HOSTS` | Comma-separated approved media/LSM hostnames |
| `DATABASE_CONFIG` | Optional external database configuration JSON/URI if used |

Repository **Variables** (non-secret):
- `LSM_COURSE_CATALOG_URL`: Authorized JSON course catalog endpoint URL (or configure `config/config.json` with `lsm.course_pages`).
- `YOUTUBE_CATEGORY_ID`: `27` (Education) by default.
- `YOUTUBE_DAILY_QUOTA_UNITS`: Numeric daily unit limit matching your Google Cloud Console quota page.

## 7. Security Rules
- Never hardcode credentials or tokens in source code, `config.json`, or workflows.
- Never print secrets in GitHub Actions logs.
- Make the repository **Private** before storing private course metadata.
- If any secret or refresh token was ever exposed in chat, logs, or commits, immediately revoke it in Google Cloud Console / Google Account Security and generate a fresh one.

## 8. Test the Connection
1. Verify credentials locally or via **Actions → YouTube Quota Monitor & Auto-Resume → Run workflow**.
2. Queue 1 authorized test video (`private` privacy status) and trigger **Actions → Process Video Batch (9 Videos)**.
3. Confirm the video appears in YouTube Studio as Private and `data/library.json` is updated with the verified YouTube URL.
