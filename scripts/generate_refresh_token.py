#!/usr/bin/env python3
"""One-time interactive OAuth 2.0 helper to generate a YouTube upload refresh token locally.

Do NOT run this in GitHub Actions. Run once on a trusted machine, copy the printed
refresh token into GitHub Actions Secrets (GOOGLE_REFRESH_TOKEN), and do not save it to git.
"""

from __future__ import annotations

import argparse
from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate YouTube OAuth 2.0 refresh token")
    parser.add_argument(
        "--client-secrets",
        required=True,
        help="Path to downloaded Google Cloud OAuth 2.0 Desktop/Web client_secret_*.json",
    )
    parser.add_argument("--port", type=int, default=8085, help="Local callback port")
    args = parser.parse_args()

    flow = InstalledAppFlow.from_client_secrets_file(args.client_secrets, scopes=SCOPES)
    creds = flow.run_local_server(port=args.port, access_type="offline", prompt="consent")

    print("\nOAuth authorization succeeded.")
    print("Store these values in GitHub Actions Secrets (never commit them):")
    print(f"GOOGLE_TOKEN_URI={creds.token_uri}")
    if creds.refresh_token:
        print("GOOGLE_REFRESH_TOKEN=<printed below — copy securely>")
        print(creds.refresh_token)
    else:
        print("No refresh_token returned. Revoke prior app access in Google Account and re-run with prompt=consent.")


if __name__ == "__main__":
    main()
