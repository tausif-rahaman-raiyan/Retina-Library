# Retina Study Library — Automated Video Collection & YouTube Publishing

A responsive study-library website (`index.html`), real-time automation management dashboard (`/dashboard`), and modular GitHub Actions pipeline that collects authorized LSM video links in batches of 9, processes them remotely with `yt-dlp` and `FFmpeg`, uploads them via YouTube Data API v3, monitors quota limits, and publishes verified YouTube URLs directly to `data/library.json`.

## Features
- **Retina Study Library (`index.html`)**: Course → Subject → Chapter → Video/PDF reader reading `data/library.json`.
- **Automation Dashboard (`/dashboard`)**: Live metrics, Batch Manager, Video Manager, Automation Controls (pause, resume, retry failed, collect, run next batch), Quota Status, and System Logs backed by `server.js` and `data/*.json`.
- **Modular Python Pipeline (`src/`)**:
  - `src/collector/`: Authorized JSON/HTML LSM link collector with pagination, deduplication, host allowlisting, SSRF blocking, and DRM exclusion.
  - `src/queue/`: Strict 9-video batch manager (`BatchManager`) and exponential-backoff queue state machine (`QueueManager`).
  - `src/downloader/`: `yt-dlp` + `FFmpeg` downloader and `ffprobe` stream integrity validator with temporary file cleanup.
  - `src/quota/`: Pacific Time YouTube API quota tracker, exhaustion detector, and automatic pause/resume scheduler.
  - `src/uploader/`: OAuth 2.0 credential refresh and chunked resumable YouTube Data API v3 uploader.
  - `src/website/`: Ordered, deduplicated `data/library.json` publisher (only commits verified `PUBLISHED` videos).
  - `src/database/`: Atomic JSON persistence (`data/videos.json`, `data/batches.json`, `data/queue.json`, `data/quota.json`, `data/system_state.json`) with worker locking.
- **GitHub Actions Engine (`.github/workflows/`)**:
  - `collect-links.yml`, `process-batch.yml`, `upload-videos.yml`, `publish-website.yml`, `quota-monitor.yml`, `retry-failed.yml`, plus `pages.yml`.

## Setup & Deployment
1. **Google Cloud & OAuth Setup**: Follow [docs/GOOGLE_CLOUD_SETUP.md](docs/GOOGLE_CLOUD_SETUP.md) for project `Retina-Study-Library` and GitHub Secrets configuration.
2. **LSM & Automation Config**: Follow [docs/GITHUB_AUTOMATION_SETUP.md](docs/GITHUB_AUTOMATION_SETUP.md) to configure `LSM_BASE_URL`, `LSM_COURSE_CATALOG_URL` (or `config/config.json`), and `SOURCE_ALLOWED_HOSTS`.
3. **GitHub Pages**: In repository **Settings → Pages**, select **GitHub Actions** as the source.

## Run Locally & Test
### Web Server & Dashboard (Node.js)
```bash
npm install
npm run dev
```
- Study Library: `http://localhost:3000/`
- Automation Dashboard: `http://localhost:3000/dashboard`

### Python Pipeline & Automated Tests
```bash
pip install -r requirements.txt
pytest -v
python -m src.main status
```
