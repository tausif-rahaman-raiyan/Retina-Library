# GitHub Actions Remote Automation Setup

See [Google Cloud & YouTube OAuth 2.0 Setup](GOOGLE_CLOUD_SETUP.md) for Google Cloud project `Retina-Study-Library`, OAuth consent screen, and secret setup.

## Architecture Overview

1. **Link Collection** (`.github/workflows/collect-links.yml`):
   - Runs `python -m src.main collect` against your configured authorized LSM catalog or course pages.
   - Deduplicates links, preserves original course/lesson order, and persists records in `data/videos.json`.
   - Calls `python -m src.main create-batch` to group up to **9** eligible videos into the next batch in `data/batches.json` and `data/queue.json`.
2. **Batch Processing** (`.github/workflows/process-batch.yml`):
   - Concurrency group `retina-video-pipeline` prevents two workers from running simultaneously.
   - Installs `ffmpeg` and Python dependencies (`yt-dlp`, `google-api-python-client`, `google-auth`, `requests`, `beautifulsoup4`).
   - Downloads, validates integrity (`ffprobe` + container/size checks), uploads via YouTube resumable upload, deletes temporary files, updates `data/videos.json` and `data/batches.json`, and calls `WebsitePublisher` to update `data/library.json`.
   - If more eligible batches remain and quota is available, dispatches the next controlled `process-batch.yml` run.
3. **Quota Monitoring & Auto-Resume** (`.github/workflows/quota-monitor.yml`):
   - Runs hourly (`cron: '15 * * * *'`) and on manual dispatch.
   - Tracks YouTube API unit usage in Pacific Time (`America/Los_Angeles`), detects quota exhaustion (`quotaExceeded` / `dailyLimitExceeded`), pauses safely, and resumes `WAITING_FOR_QUOTA` videos automatically once the Pacific midnight reset occurs.
4. **Automatic Retry** (`.github/workflows/retry-failed.yml`):
   - Runs every 6 hours (`cron: '45 */6 * * *'`) and on manual dispatch, requeueing failed videos whose exponential backoff window has elapsed.
5. **Website Integration** (`.github/workflows/publish-website.yml` + `pages.yml`):
   - Syncs only `PUBLISHED` videos with confirmed YouTube IDs into `data/library.json` and deploys GitHub Pages.

## Required Missing Configuration Before First Run
Because your specific external LSM's HTML structure or API endpoint is private to your account, configure one of the following before running `collect-links.yml`:
- Set `LSM_BASE_URL` and `LSM_COURSE_CATALOG_URL` (pointing to an authorized JSON course catalog matching `{ "courses": [{ "id": "...", "title": "...", "lessons": [{ "title": "...", "video_url": "https://..." }] }] }`), **or**
- Copy `config/config.example.json` to `config/config.json` and configure `lsm.course_pages` + `lsm.html_selectors` for your authorized course pages.
- Set `SOURCE_ALLOWED_HOSTS` to the exact approved domain(s) serving your authorized media files.

## Safety & Compliance
- Only process media you own or have explicit permission to download and republish.
- The collector and validator reject private/loopback SSRF targets, credential-bearing URLs, and DRM streams (`.mpd`, `.ism`, Widevine/FairPlay/PlayReady).
- Never add LMS passwords, cookies, or protected extraction bypasses.
