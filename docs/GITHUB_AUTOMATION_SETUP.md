# GitHub-hosted YouTube uploader setup

## Safety and scope
This workflow accepts only explicitly authorized, direct-download HTTPS media files from approved hostnames. It does not sign into Retina LMS, crawl LMS pages, reuse LMS cookies, extract hidden player URLs, or bypass DRM/access controls. Do not submit protected streaming links, signed/query-token URLs, or URLs containing credentials.

## Repository
Make this repository **Private** before configuring upload automation. Do not commit API keys, OAuth secrets, refresh tokens, LMS passwords, cookies, or signed URLs.

## Google OAuth
Enable YouTube Data API v3. Authorize your own channel with scope:
`https://www.googleapis.com/auth/youtube.upload`
Use a supported OAuth consent flow to obtain a refresh token. Keep it secret. Rotate any credentials previously exposed in chat.

## GitHub Actions secrets
Repository → Settings → Secrets and variables → Actions:
- `YOUTUBE_CLIENT_ID`
- `YOUTUBE_CLIENT_SECRET`
- `YOUTUBE_REFRESH_TOKEN`
- `SOURCE_ALLOWED_HOSTS`: comma-separated approved direct-download hostnames. Only include a hostname if its owner permits this use and it serves direct downloadable media without login cookies.

Optional repository variable:
- `YOUTUBE_PRIVACY`: private (default), unlisted, or public.

## Run
Actions → Authorized YouTube upload batch → Run workflow.
Provide course_id and subject_id already present in data/library.json, chapter_id, chapter_title, and videos_json.

Example shape (placeholder only):
`[{"title":"Lesson 1","url":"https://downloads.example.org/lesson-1.mp4"}]`

Batch size is 1-9. Files are downloaded to temporary runner storage, uploaded sequentially using YouTube resumable upload, and their YouTube IDs/URLs are added to the chapter's videos array in data/library.json.

## Limits
This is a manually triggered batch workflow, not a persistent server. GitHub-hosted runners are temporary and have time/storage limits. A failed run may have uploaded some videos already; inspect your YouTube channel and library.json before retrying to avoid duplicates. This first version does not automatically persist pending source URLs or wait for a quota reset. It also does not support LMS pages or protected player URLs.
