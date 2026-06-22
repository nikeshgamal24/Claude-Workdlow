"""
Push a JSON array of job records (produced by scrape_job_listings.py) into a
new Google Sheet, owned by whichever Google account authorizes the OAuth flow.

First run opens a browser window to authorize against credentials.json and
caches the resulting token in token.json so future runs don't need to re-auth.

Usage:
    python tools/push_jobs_to_sheets.py --input .tmp/ai_engineer_jobs.json --title "AI Engineer Jobs"
"""

import argparse
import json
import os
import sys

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
]
CREDENTIALS_PATH = "credentials.json"
TOKEN_PATH = "token.json"

COLUMNS = [
    "title", "location", "salary", "employment_type", "experience_level",
    "category", "role_tag", "posted_time", "description_excerpt", "apply_url",
]


def get_credentials() -> Credentials:
    creds = None
    if os.path.exists(TOKEN_PATH):
        creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CREDENTIALS_PATH):
                print(f"{CREDENTIALS_PATH} not found. See workflows/ for setup instructions.", file=sys.stderr)
                sys.exit(1)
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_PATH, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_PATH, "w") as f:
            f.write(creds.to_json())
    return creds


def jobs_to_rows(jobs: list[dict]) -> list[list[str]]:
    header = [c.replace("_", " ").title() for c in COLUMNS]
    rows = [header]
    for job in jobs:
        rows.append([job.get(c) or "" for c in COLUMNS])
    return rows


def create_sheet_with_jobs(creds: Credentials, title: str, jobs: list[dict]) -> str:
    service = build("sheets", "v4", credentials=creds)

    spreadsheet = service.spreadsheets().create(
        body={"properties": {"title": title}}
    ).execute()
    spreadsheet_id = spreadsheet["spreadsheetId"]
    sheet_id = spreadsheet["sheets"][0]["properties"]["sheetId"]

    rows = jobs_to_rows(jobs)
    service.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id,
        range="A1",
        valueInputOption="RAW",
        body={"values": rows},
    ).execute()

    service.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={
            "requests": [
                {"repeatCell": {
                    "range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1},
                    "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                    "fields": "userEnteredFormat.textFormat.bold",
                }},
                {"updateSheetProperties": {
                    "properties": {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}},
                    "fields": "gridProperties.frozenRowCount",
                }},
                {"setBasicFilter": {
                    "filter": {"range": {
                        "sheetId": sheet_id, "startRowIndex": 0,
                        "endRowIndex": len(rows), "startColumnIndex": 0, "endColumnIndex": len(COLUMNS),
                    }}
                }},
                {"autoResizeDimensions": {
                    "dimensions": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 0, "endIndex": len(COLUMNS)}
                }},
            ]
        },
    ).execute()

    return f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}"


def main():
    parser = argparse.ArgumentParser(description="Push scraped job listings JSON into a new Google Sheet.")
    parser.add_argument("--input", required=True, help="Path to JSON array of job records.")
    parser.add_argument("--title", required=True, help="Title for the new Google Sheet.")
    args = parser.parse_args()

    with open(args.input) as f:
        jobs = json.load(f)
    if not jobs:
        print("No jobs found in input file.", file=sys.stderr)
        sys.exit(1)

    creds = get_credentials()
    url = create_sheet_with_jobs(creds, args.title, jobs)
    print(f"\nDone. {len(jobs)} jobs written to: {url}")


if __name__ == "__main__":
    main()
