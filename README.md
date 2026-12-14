# Retina Study Library

A static, responsive study-library dashboard. **There is no login or sign-up page**: the dashboard opens directly.

## Features
- Course → Subject → Chapter → Videos / PDFs navigation
- Responsive dark dashboard
- Search subjects and chapter names
- HTML5 video player for authorized direct video URLs
- Built-in browser PDF viewer for authorized PDF URLs
- Editable JSON content catalog
- GitHub Pages deployment workflow

## Add course content

Edit [data/library.json](data/library.json). A chapter can contain videos and PDFs:

```json
{
  "id": "cell-structure",
  "title": "Cell Structure",
  "videos": [
    {
      "title": "Introduction to Cell",
      "url": "https://your-authorized-host.example/video.mp4"
    }
  ],
  "pdfs": [
    {
      "title": "Cell Structure Notes",
      "url": "https://your-authorized-host.example/notes.pdf"
    }
  ]
}
```

Add that chapter object inside the appropriate subject's `chapters` array. Use stable unique IDs and valid JSON.

## Content and access rules
- Add only videos and PDFs you own or are explicitly authorized to use.
- Use official download/export links or links provided for your account.
- The HTML5 player expects a browser-compatible direct media URL. Some hosts block embedding or require signed URLs; use the host's permitted embed/player option in that case.
- The PDF viewer expects a browser-accessible PDF URL. Some hosts block cross-origin viewing; open the official document link in a new tab instead.
- Do not add LMS passwords, session cookies, API keys, private tokens, or other secrets to this repository. Do not commit protected LMS files or bypass access controls.
- GitHub Pages is static hosting; it does not provide private user authentication or secure media storage. This initial version is a personal dashboard, not a secure content server.

## Run locally
Serve the repository folder with any static HTTP server, then open its local URL. For example:

```bash
python -m http.server 8000
```

Open `http://localhost:8000`.

## Deploy
Push to the `main` branch. In GitHub, open **Settings → Pages** and choose **GitHub Actions** as the build/deployment source. The included workflow publishes the static site.


## GitHub-hosted YouTube upload workflow

See [GitHub automation setup](docs/GITHUB_AUTOMATION_SETUP.md). The manual Actions workflow accepts up to nine **authorized direct-download media URLs** and uploads them sequentially to the connected YouTube channel. On success it adds the returned YouTube IDs and links to the selected chapter in `data/library.json`.

Workflow: **Actions → Authorized YouTube upload batch → Run workflow**.

This workflow does not access LMS accounts, scrape LMS pages, use LMS cookies, or extract protected streaming URLs. The repository must be private before using any source metadata that should not be public. Configure the required GitHub Actions secrets before running it.
