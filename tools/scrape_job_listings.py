"""
Scrape paginated job-board listing pages via FireCrawl and parse them into
structured records using deterministic regex parsing (not LLM extraction --
FireCrawl's "json" extraction mode was tested against this site and silently
dropped ~63% of listings per page; markdown + regex captured 30/30).

Usage:
    python tools/scrape_job_listings.py \
        --url-template "https://dailyremote.com/?search=ai%20engineer&page={page}" \
        --output .tmp/ai_engineer_jobs.json

    python tools/scrape_job_listings.py \
        --url-template "https://dailyremote.com/?search=ai%20engineer&page={page}" \
        --pages 75 --output .tmp/ai_engineer_jobs.json
"""

import argparse
import json
import math
import os
import re
import sys
import time

import requests
from dotenv import load_dotenv

FIRECRAWL_SCRAPE_URL = "https://api.firecrawl.dev/v2/scrape"
DEFAULT_MAX_PAGES = 300
DEFAULT_DELAY_SECONDS = 0.5
DEFAULT_RETRIES = 3

JOB_TITLE_RE = re.compile(
    r"^## \[(?P<title>.*?)\]\((?P<apply_url>https://[^)]*?/remote-job/[^)]+)\)",
    re.MULTILINE,
)
EMPLOYMENT_POSTED_RE = re.compile(r"\n\n(?P<employment_type>[^\n]*)\n·(?P<posted_time>[^\n]*)\n")
LOCATION_RE = re.compile(r"🌎\s*\n*\s*(?P<location>.*?)(?:💵|⭐|\[|\n\n)", re.S)
SALARY_RE = re.compile(r"💵\s*(?P<salary>.*?)(?:⭐|\[)")
EXPERIENCE_RE = re.compile(r"⭐\s*(?P<experience>.*?)\[")
TAG_RE = re.compile(r"\[([^\]]+)\]\(https://[^)]*?/remote-[a-z-]+-jobs\)")
DESCRIPTION_RE = re.compile(
    r"\]\(https://[^)]*?/remote-[a-z-]+-jobs\)\s*\n\n(?P<description>.*?)\n\n", re.S
)
TOTAL_JOBS_RE = re.compile(r"([\d,]+)\+?\s*[Jj]obs")


def fetch_page_markdown(url: str, api_key: str, retries: int = DEFAULT_RETRIES) -> str:
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {"url": url, "onlyMainContent": True, "formats": ["markdown"]}

    for attempt in range(1, retries + 1):
        resp = requests.post(FIRECRAWL_SCRAPE_URL, headers=headers, json=payload, timeout=60)
        if resp.status_code == 200:
            data = resp.json()
            if not data.get("success"):
                raise RuntimeError(f"FireCrawl reported failure for {url}: {data}")
            return data["data"]["markdown"]
        if resp.status_code == 429:
            wait = 2 ** attempt
            print(f"  rate limited, waiting {wait}s before retry {attempt}/{retries}...", file=sys.stderr)
            time.sleep(wait)
            continue
        if resp.status_code >= 500:
            wait = 2 ** attempt
            print(f"  server error {resp.status_code}, retry {attempt}/{retries} in {wait}s...", file=sys.stderr)
            time.sleep(wait)
            continue
        raise RuntimeError(f"FireCrawl request failed ({resp.status_code}): {resp.text[:500]}")

    raise RuntimeError(f"Failed to fetch {url} after {retries} retries")


def parse_listing_markdown(markdown: str) -> list[dict]:
    chunks = re.split(r"(?=^## \[)", markdown, flags=re.MULTILINE)
    jobs = []
    for chunk in chunks:
        title_match = JOB_TITLE_RE.match(chunk)
        if not title_match:
            continue  # not a job card (e.g. footer/signup sections)

        employment_match = EMPLOYMENT_POSTED_RE.search(chunk)
        location_match = LOCATION_RE.search(chunk)
        salary_match = SALARY_RE.search(chunk)
        experience_match = EXPERIENCE_RE.search(chunk)
        description_match = DESCRIPTION_RE.search(chunk)
        tags = TAG_RE.findall(chunk)

        jobs.append({
            "title": title_match.group("title").strip(),
            "apply_url": title_match.group("apply_url").strip(),
            "employment_type": employment_match.group("employment_type").strip() if employment_match else None,
            "posted_time": employment_match.group("posted_time").strip() if employment_match else None,
            "location": location_match.group("location").strip() if location_match else None,
            "salary": salary_match.group("salary").strip() if salary_match else None,
            "experience_level": experience_match.group("experience").strip() if experience_match else None,
            "category": tags[0].lstrip("💼 ").strip() if len(tags) > 0 else None,
            "role_tag": tags[1].strip() if len(tags) > 1 else None,
            "description_excerpt": description_match.group("description").strip() if description_match else None,
        })
    return jobs


def detect_total_pages(markdown: str, jobs_on_first_page: int) -> int | None:
    match = TOTAL_JOBS_RE.search(markdown)
    if not match or not jobs_on_first_page:
        return None
    total_jobs = int(match.group(1).replace(",", ""))
    return math.ceil(total_jobs / jobs_on_first_page)


def scrape_job_listings(url_template: str, pages: int | None, start_page: int,
                         max_pages: int, delay: float, api_key: str) -> list[dict]:
    all_jobs = []
    seen_urls = set()
    page = start_page
    total_pages = pages

    while True:
        if total_pages is not None and page > start_page + total_pages - 1:
            break
        if page - start_page >= max_pages:
            print(f"Hit max-pages safety cap ({max_pages}), stopping.", file=sys.stderr)
            break

        url = url_template.format(page=page)
        print(f"Fetching page {page}" + (f"/{start_page + total_pages - 1}" if total_pages else "") + f": {url}")
        try:
            markdown = fetch_page_markdown(url, api_key)
        except RuntimeError as e:
            print(f"  FAILED page {page}: {e}", file=sys.stderr)
            page += 1
            continue

        page_jobs = parse_listing_markdown(markdown)
        if not page_jobs:
            print(f"  no jobs found on page {page}, assuming end of results.")
            break

        new_count = 0
        for job in page_jobs:
            if job["apply_url"] not in seen_urls:
                seen_urls.add(job["apply_url"])
                all_jobs.append(job)
                new_count += 1
        print(f"  parsed {len(page_jobs)} jobs ({new_count} new, {len(page_jobs) - new_count} duplicate)")

        if page == start_page and total_pages is None and pages is None:
            detected = detect_total_pages(markdown, len(page_jobs))
            if detected:
                total_pages = detected
                print(f"  auto-detected {detected} total pages from listed job count")

        page += 1
        time.sleep(delay)

    return all_jobs


def main():
    parser = argparse.ArgumentParser(description="Scrape paginated job board listings via FireCrawl.")
    parser.add_argument("--url-template", required=True,
                         help='URL with a {page} placeholder, e.g. "https://dailyremote.com/?search=ai%%20engineer&page={page}"')
    parser.add_argument("--pages", type=int, default=None,
                         help="Number of pages to scrape. Omit to auto-detect from the first page's job count.")
    parser.add_argument("--start-page", type=int, default=1)
    parser.add_argument("--max-pages", type=int, default=DEFAULT_MAX_PAGES,
                         help="Safety cap in case auto-detection misfires.")
    parser.add_argument("--delay", type=float, default=DEFAULT_DELAY_SECONDS,
                         help="Seconds to wait between page requests.")
    parser.add_argument("--output", required=True, help="Path to write the resulting JSON array of jobs.")
    args = parser.parse_args()

    load_dotenv()
    api_key = os.environ.get("FIRECRAWL_API_KEY")
    if not api_key:
        print("FIRECRAWL_API_KEY not set in .env", file=sys.stderr)
        sys.exit(1)

    if "{page}" not in args.url_template:
        print("--url-template must contain a {page} placeholder", file=sys.stderr)
        sys.exit(1)

    jobs = scrape_job_listings(
        url_template=args.url_template,
        pages=args.pages,
        start_page=args.start_page,
        max_pages=args.max_pages,
        delay=args.delay,
        api_key=api_key,
    )

    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    with open(args.output, "w") as f:
        json.dump(jobs, f, indent=2)

    print(f"\nDone. {len(jobs)} unique jobs written to {args.output}")


if __name__ == "__main__":
    main()
