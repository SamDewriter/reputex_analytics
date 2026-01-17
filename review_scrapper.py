import time
import re
import os
import pandas as pd
import psycopg2
from psycopg2.extras import execute_values
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from dotenv import load_dotenv

# Load variables from .env file
load_dotenv()

# --- DATABASE CONFIGURATION ---
DB_CONFIG = {
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASSWORD"),
    "host": os.getenv("DB_HOST"),
    "port": os.getenv("DB_PORT")
}
OUTPUT_FOLDER = "scrapped_reviews"
REVIEW_URL_TEMPLATE = "https://www.trustpilot.com/review/{domain}?page={page}"

def init_db():
    """Initializes the database table with a unique constraint for idempotency."""
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    create_table_query = """
    CREATE TABLE IF NOT EXISTS trustpilot_reviews (
        id SERIAL PRIMARY KEY,
        company VARCHAR(100),
        reviewer_name VARCHAR(255),
        review_text TEXT,
        star_rating INTEGER,
        review_date VARCHAR(100),
        scraped_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT unique_review_idx UNIQUE (company, reviewer_name, review_text, review_date)
    );
    """
    cur.execute(create_table_query)
    conn.commit()
    cur.close()
    conn.close()

def load_to_postgres(rows):
    """
    Inserts data into PostgreSQL. 
    Uses ON CONFLICT DO NOTHING to ensure idempotency.
    """
    if not rows:
        return

    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    
    # The 'ON CONFLICT' clause targets our UNIQUE constraint
    upsert_query = """
    INSERT INTO trustpilot_reviews (company, reviewer_name, review_text, star_rating, review_date)
    VALUES %s
    ON CONFLICT (company, reviewer_name, review_text, review_date) 
    DO NOTHING;
    """
    
    # Prepare data tuple for execute_values
    data = [(r['company'], r['reviewer_name'], r['review_text'], r['star_rating'], r['review_date']) for r in rows]
    
    try:
        execute_values(cur, upsert_query, data)
        conn.commit()
        print(f"   ✅ Database: Processed {len(rows)} rows (Duplicates skipped).")
    except Exception as e:
        conn.rollback()
        print(f"   ❌ Database Error: {e}")
    finally:
        cur.close()
        conn.close()

def parse_reviews_from_html(html: str, page: int, domain: str):
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select('[data-testid="service-review-card-v2"]')
    rows = []
    
    for root in cards:
        # --- IMPROVED NAME SELECTOR ---
        # We try multiple common attributes used by Trustpilot for the reviewer name
        name_el = (
            root.select_one('[data-testid="consumer-name-typography"]') or
            root.select_one('[data-consumer-name-typography="true"]') or
            root.select_one('[data-testid*="consumer-name"]') or
            root.select_one('span[class*="typography_appearance-default"][class*="typography_weight-medium"]')
        )
        
        name = name_el.get_text(strip=True) if name_el else "Anonymous"

        # --- TEXT SELECTOR ---
        text_el = root.select_one('[data-service-review-text-typography="true"]')
        review_text = text_el.get_text(strip=True) if text_el else None

        # --- RATING SELECTOR ---
        star_el = root.select_one('[data-service-review-rating]')
        star_rating = None
        if star_el and star_el.has_attr("data-service-review-rating"):
            m = re.search(r'(\d+)', star_el["data-service-review-rating"])
            star_rating = int(m.group(1)) if m else None

        # --- DATE SELECTOR ---
        date_el = root.select_one('[data-service-review-date-time-ago]')
        review_date = date_el.get_text(strip=True) if date_el else None

        rows.append({
            "company": domain,
            "reviewer_name": name,
            "review_text": review_text,
            "star_rating": star_rating,
            "review_date": review_date,
        })
    return rows

def main(pages_per_company=5, headless=False):
    # Initialize DB table first
    init_db()
    # Logic to ensure the directory exists
    if not os.path.exists(OUTPUT_FOLDER):
        os.makedirs(OUTPUT_FOLDER)
        print(f"📁 Created folder: {OUTPUT_FOLDER}")

    target_domains = ["flutterwave.com", "paystack.com", "kudabank.com", "jumia.ng", "dhl.com"]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context()
        page = context.new_page()

        page.goto("https://www.trustpilot.com/users/connect", wait_until="domcontentloaded")
        print("✅ Please log in manually.")
        input("Press ENTER here after you are fully logged in...")

        for domain in target_domains:
            company_data_accumulator = []
            print(f"\n🚀 Scraping: {domain}")
            
            for pg in range(1, pages_per_company + 1):
                url = REVIEW_URL_TEMPLATE.format(domain=domain, page=pg)
                try:
                    page.goto(url, wait_until="domcontentloaded")
                    time.sleep(2)
                    
                    html = page.content()
                    rows = parse_reviews_from_html(html, pg, domain)

                    if not rows:
                        print(f"   - Page {pg}: No review found.")
                        break
                    
                    # Load to Postgres immediately for each page (Idempotent)
                    load_to_postgres(rows)
                    # . Add to our accumulator for the CSV
                    company_data_accumulator.extend(rows)
                    print(f"   - Page {pg}: Scraped {len(rows)} reviews")
                    
                except Exception as e:
                    print(f"   - Error on page {pg}: {e}")

            # 3. CSV LOGIC: Save the full dataset for the specific company
            if company_data_accumulator:
                df = pd.DataFrame(company_data_accumulator)
                # Format filename: e.g., 'flutterwave_com_reviews.csv'
                filename = f"{domain.replace('.', '_')}_reviews.csv"
                file_path = os.path.join(OUTPUT_FOLDER, filename)
                
                df.to_csv(file_path, index=False)
                print(f"💾 Saved {len(company_data_accumulator)} reviews to: {file_path}")

        browser.close()
    print("\nAll tasks complete.")

if __name__ == "__main__":
    main(pages_per_company=30)