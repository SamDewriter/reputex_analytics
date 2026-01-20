# dynamic_scrapper.py
import os
import time
import re
from datetime import datetime, timezone

import pandas as pd
from bs4 import BeautifulSoup
from dotenv import load_dotenv
import psycopg2
from psycopg2.extras import execute_values
from playwright.sync_api import sync_playwright

load_dotenv()

COMPANIES = [
    {"company": "DHL", "domain": "dhl.com"},
    {"company": "Jumia", "domain": "jumia.com"},
    {"company": "Kuda Bank", "domain": "kudabank.com"},
    {"company": "Paystack", "domain": "paystack.com"},
    {"company": "Flutterwave", "domain": "flutterwave.com"},
]

REVIEW_URL_TEMPLATE = "https://www.trustpilot.com/review/{domain}?page={page}"

def parse_reviews_from_html(html: str, page_num: int, company: str):
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select('[data-testid="service-review-card-v2"]')
    rows = []

    for root in cards:
        name_el = (
            root.select_one('[data-testid="consumer-name-typography"]') or
            root.select_one('[data-consumer-name-typography="true"]') or
            root.select_one('[data-testid*="consumer-name"]')
        )
        name = name_el.get_text(strip=True) if name_el else None

        reviews_count_el = root.select_one('[data-consumer-reviews-count-typography="true"]')
        m = re.search(r'(\d+)', reviews_count_el.get_text(strip=True)) if reviews_count_el else None
        reviews_count = int(m.group(1)) if m else None

        text_el = root.select_one('[data-service-review-text-typography="true"]')
        review_text = text_el.get_text(strip=True) if text_el else None

        star_el = root.select_one('[data-service-review-rating]')
        star_rating = None
        if star_el and star_el.has_attr("data-service-review-rating"):
            m = re.search(r'(\d+)', star_el["data-service-review-rating"])
            star_rating = int(m.group(1)) if m else None

        date_el = root.select_one('[data-service-review-date-time-ago]')
        review_date = date_el.get_text(strip=True) if date_el else None

        rows.append({
            "company": company,
            "page": page_num,
            "reviewer_name": name,
            "reviews_count": reviews_count,
            "review_text": review_text,
            "star_rating": star_rating,
            "review_date": review_date,
        })

    return rows

def get_db_conn():
    return psycopg2.connect(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
    )

def insert_reviews(rows):
    if not rows:
        return 0

    sql = """
    INSERT INTO trustpilot_reviews
    (company, page_num, reviewer_name, reviews_count, review_text, star_rating, review_date, scraped_at)
    VALUES %s
    ON CONFLICT (company, reviewer_name, star_rating, review_date, review_text)
    DO NOTHING
    """

    now = datetime.now(timezone.utc)

    values = []
    for r in rows:
        values.append((
            r.get("company"),
            r.get("page"),
            r.get("reviewer_name"),
            r.get("reviews_count"),
            r.get("review_text"),
            r.get("star_rating"),
            r.get("review_date"),
            now,
        ))

    conn = get_db_conn()
    try:
        with conn.cursor() as cur:
            execute_values(cur, sql, values, page_size=200)
        conn.commit()
        return len(values)
    finally:
        conn.close()

def main(pages=range(1, 10), headless=False):
    all_rows_for_csv = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            viewport={"width": 1280, "height": 800},
        )
        page = context.new_page()
        page.set_default_navigation_timeout(60000)
        page.set_default_timeout(60000)

        page.goto("https://www.trustpilot.com", wait_until="domcontentloaded")
        try:
            page.click("button#onetrust-accept-btn-handler", timeout=5000)
        except Exception:
            pass

        for c in COMPANIES:
            company = c["company"]
            domain = c["domain"]
            company_rows = []

            for pg in pages:
                url = REVIEW_URL_TEMPLATE.format(domain=domain, page=pg)
                try:
                    page.goto(url, wait_until="domcontentloaded")
                except Exception as e:
                    print(f"{company} page {pg}: goto failed -> {e}")
                    continue

                try:
                    page.wait_for_selector('[data-testid="service-review-card-v2"]', timeout=20000)
                except Exception:
                    print(f"{company} page {pg}: review cards not found")
                    continue

                html = page.content()
                rows = parse_reviews_from_html(html, page_num=pg, company=company)

                if not rows:
                    print(f"{company} page {pg}: parsed 0 rows")
                else:
                    print(f"{company} page {pg}: scraped {len(rows)}")
                    company_rows.extend(rows)

                time.sleep(2)

            attempted = insert_reviews(company_rows)
            all_rows_for_csv.extend(company_rows)
            print(f"{company}: total scraped={len(company_rows)} insert_attempted={attempted}")

            time.sleep(5)

        browser.close()

    df = pd.DataFrame(all_rows_for_csv)
    out_csv = "trustpilot_reviews_all_companies.csv"
    df.to_csv(out_csv, index=False)
    print(f"Saved -> {out_csv}")


if __name__ == "__main__":
    main()
