"""
db/retrievers.py
Pre-built query functions for the Shuddh Swad SQLite database.
The LangGraph retrieve_data node calls these instead of letting the LLM
freehand SQL every time — more reliable for a demo.

Also provides a guarded raw-SQL fallback for edge-case queries.
"""

import sqlite3
import json
import re
from typing import Optional

# Path is resolved at call time via ensure_database()
_DB_PATH: Optional[str] = None


def set_db_path(path: str) -> None:
    """Called once at startup (from app.py) so retrievers know where the DB is."""
    global _DB_PATH
    _DB_PATH = path


def _get_conn() -> sqlite3.Connection:
    if not _DB_PATH:
        raise RuntimeError("DB path not set. Call set_db_path() first.")
    conn = sqlite3.connect(_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# ─── READ-ONLY GUARD ────────────────────────────────────────────────────────

_FORBIDDEN = re.compile(
    r'\b(INSERT|UPDATE|DELETE|DROP|ALTER|ATTACH|PRAGMA|CREATE|REPLACE|TRUNCATE)\b',
    re.IGNORECASE
)


def _safe_query(sql: str) -> str:
    """
    Run a raw SQL query only if it passes the read-only guard.
    Returns JSON-serialized results or an error string.
    """
    if _FORBIDDEN.search(sql):
        return "⚠️ Query rejected: only SELECT statements are allowed."
    try:
        conn = _get_conn()
        cur = conn.execute(sql)
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return json.dumps(rows, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"SQL error: {e}"


# ─── PRE-BUILT RETRIEVERS ────────────────────────────────────────────────────

def get_company_info() -> str:
    """Returns brand details, contact info, social links."""
    conn = _get_conn()
    row = conn.execute("SELECT * FROM company_info LIMIT 1").fetchone()
    conn.close()
    if not row:
        return "Company info not found."
    d = dict(row)
    return (
        f"Brand: {d['brand_name']}\n"
        f"Tagline: {d['tagline']}\n"
        f"Description: {d['description']}\n"
        f"Website: {d['website_url']}\n"
        f"Address: {d['address']}\n"
        f"Phone / WhatsApp: {d['phone']} | {d['whatsapp_link']}\n"
        f"Email: {d['email']}\n"
        f"Support Hours: {d['support_hours']}\n"
        f"Instagram: {d['instagram_url']}\n"
        f"Founded Story: {d['founded_story']}\n"
    )


def get_all_products() -> str:
    """Returns all products with their variants (pack sizes + prices)."""
    conn = _get_conn()
    products = conn.execute(
        "SELECT id, name, url, category, description, shelf_life_days, "
        "storage_instructions, shipping_info, preservatives, rating, rating_count, "
        "units_sold, base_price_inr, mrp_inr, discount_pct "
        "FROM products ORDER BY id"
    ).fetchall()

    result = []
    for p in products:
        p = dict(p)
        variants = conn.execute(
            "SELECT variant_label, weight_grams, price_inr, savings_inr, "
            "is_best_seller, availability FROM product_variants WHERE product_id = ?",
            (p["id"],)
        ).fetchall()
        variants_text = "\n".join([
            f"    • {v['variant_label']}: ₹{v['price_inr']} "
            f"(saves ₹{v['savings_inr']}) — {v['availability']}"
            + (" ⭐ Best Seller" if v["is_best_seller"] else "")
            for v in variants
        ])
        result.append(
            f"🍪 {p['name']}\n"
            f"  URL: {p['url']}\n"
            f"  Category: {p['category']}\n"
            f"  Description: {p['description']}\n"
            f"  Rating: {p['rating']}/5 ({p['rating_count']} ratings, {p['units_sold']} sold)\n"
            f"  Shelf Life: {p['shelf_life_days']} days | Storage: {p['storage_instructions']}\n"
            f"  Shipping: {p['shipping_info']}\n"
            f"  Preservatives: {p['preservatives']}\n"
            f"  Discount: {p['discount_pct']}% off (MRP ₹{p['mrp_inr']})\n"
            f"  Pack Options:\n{variants_text}\n"
        )
    conn.close()
    return "\n".join(result)


def get_product_by_name(name: str) -> str:
    """Fuzzy-search a product by name (case-insensitive, partial match)."""
    conn = _get_conn()
    products = conn.execute(
        "SELECT id, name, url, category, description, shelf_life_days, "
        "storage_instructions, shipping_info, preservatives, rating, rating_count, "
        "units_sold, base_price_inr, mrp_inr, discount_pct "
        "FROM products WHERE LOWER(name) LIKE ?",
        (f"%{name.lower()}%",)
    ).fetchall()

    if not products:
        return f"No product found matching '{name}'."

    result = []
    for p in products:
        p = dict(p)
        variants = conn.execute(
            "SELECT variant_label, weight_grams, price_inr, savings_inr, "
            "is_best_seller, availability FROM product_variants WHERE product_id = ?",
            (p["id"],)
        ).fetchall()
        variants_text = "\n".join([
            f"    • {v['variant_label']}: ₹{v['price_inr']} "
            f"(saves ₹{v['savings_inr']}) — {v['availability']}"
            + (" ⭐ Best Seller" if v["is_best_seller"] else "")
            for v in variants
        ])
        result.append(
            f"🍪 {p['name']}\n"
            f"  URL: {p['url']}\n"
            f"  Description: {p['description']}\n"
            f"  Rating: {p['rating']}/5 ({p['rating_count']} ratings)\n"
            f"  Shelf Life: {p['shelf_life_days']} days | Storage: {p['storage_instructions']}\n"
            f"  Preservatives: {p['preservatives']}\n"
            f"  Discount: {p['discount_pct']}% off (MRP ₹{p['mrp_inr']})\n"
            f"  Pack Options:\n{variants_text}\n"
        )
    conn.close()
    return "\n".join(result)


def get_faqs(category: Optional[str] = None) -> str:
    """
    Returns FAQ entries, optionally filtered by category.
    Known categories: 'Product & Quality', 'Ordering & Gifting',
                      'Payment & Shipping', 'Returns & Support'
    """
    conn = _get_conn()
    if category:
        rows = conn.execute(
            "SELECT category, question, answer FROM faqs "
            "WHERE LOWER(category) LIKE ? ORDER BY id",
            (f"%{category.lower()}%",)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT category, question, answer FROM faqs ORDER BY id"
        ).fetchall()
    conn.close()

    if not rows:
        return "No FAQs found."
    return "\n".join([
        f"[{r['category']}]\nQ: {r['question']}\nA: {r['answer']}\n"
        for r in rows
    ])


def get_marketplaces() -> str:
    """Returns all marketplace listings where Shuddh Swad products are sold."""
    conn = _get_conn()
    rows = conn.execute("SELECT marketplace_name, url FROM marketplaces ORDER BY id").fetchall()
    conn.close()
    lines = []
    for r in rows:
        url = r["url"] or "URL not available"
        lines.append(f"• {r['marketplace_name']}: {url}")
    return "Shuddh Swad is available on:\n" + "\n".join(lines)


def get_reviews(product_name: Optional[str] = None) -> str:
    """Returns product reviews, optionally filtered by product name."""
    conn = _get_conn()
    if product_name:
        rows = conn.execute(
            "SELECT pr.reviewer_name, pr.star_rating, pr.review_text, p.name "
            "FROM product_reviews pr JOIN products p ON p.id = pr.product_id "
            "WHERE LOWER(p.name) LIKE ? ORDER BY pr.star_rating DESC",
            (f"%{product_name.lower()}%",)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT pr.reviewer_name, pr.star_rating, pr.review_text, p.name "
            "FROM product_reviews pr JOIN products p ON p.id = pr.product_id "
            "ORDER BY pr.star_rating DESC"
        ).fetchall()
    conn.close()
    if not rows:
        return "No reviews found."
    return "\n".join([
        f"⭐{'⭐' * (r['star_rating'] - 1)} {r['reviewer_name']} (on {r['name']}): {r['review_text']}"
        for r in rows
    ])


def get_site_pages() -> str:
    """Returns key site page URLs (useful for directing users)."""
    conn = _get_conn()
    rows = conn.execute("SELECT page_name, url FROM site_pages ORDER BY id").fetchall()
    conn.close()
    return "\n".join([f"• {r['page_name']}: {r['url']}" for r in rows])


def raw_sql_query(sql: str) -> str:
    """Fallback: run an arbitrary read-only SELECT query."""
    return _safe_query(sql)
