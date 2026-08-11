"""
graph/nodes.py
The four LangGraph node functions:
  1. classify_and_route  — classify intent + detect language
  2. retrieve_data       — fetch relevant DB context
  3. generate_response   — main LLM response generation
  4. format_and_guard    — final polish + link injection
"""

import json
import logging
from typing import Any, Dict

from langchain_core.messages import HumanMessage, AIMessage

from db.retrievers import (
    get_all_products,
    get_product_by_name,
    get_faqs,
    get_company_info,
    get_marketplaces,
    get_reviews,
    get_site_pages,
    raw_sql_query,
)
from prompts.system_prompt import build_system_prompt

logger = logging.getLogger(__name__)

# ─── Injected at app startup ──────────────────────────────────────────────────
# We store the LLMFallbackManager instance here so all nodes share it.
_llm_manager = None


def set_llm_manager(manager) -> None:
    global _llm_manager
    _llm_manager = manager


# ─── Helper: convert LangChain messages → plain dicts for LLM calls ───────────

def _to_plain_messages(messages, last_n: int = 8) -> list:
    """
    Convert LangChain BaseMessage objects to plain {"role": ..., "content": ...} dicts.
    Keeps only the last `last_n` messages to stay within context limits.
    """
    plain = []
    for msg in messages[-last_n:]:
        if isinstance(msg, HumanMessage):
            plain.append({"role": "user", "content": msg.content})
        elif isinstance(msg, AIMessage):
            plain.append({"role": "assistant", "content": msg.content})
    return plain


# ─── NODE 1: classify_and_route ───────────────────────────────────────────────

CLASSIFY_SYSTEM = """You are a query classifier for an Indian food brand chatbot.
Given a customer message, return a JSON object with exactly two keys:
  "query_type": one of ["product_info", "pricing", "faq_policy", "order_tracking",
                        "greeting_smalltalk", "out_of_scope"]
  "language_style": one of ["english", "hindi", "hinglish"]

Definitions:
- product_info: questions about product ingredients, taste, shelf life, varieties, reviews
- pricing: questions about price, discounts, packs, offers, how much
- faq_policy: questions about shipping, returns, payment, delivery, COD, tracking steps
- order_tracking: asking about a specific existing order status/location
- greeting_smalltalk: greetings, thanks, casual chat, "who are you"
- out_of_scope: nothing to do with food, the brand, or shopping

Language detection:
- hindi: message is in Devanagari script
- hinglish: message is in Roman script but mixing Hindi words (e.g. "bhai", "kya", "thekua", "kal", "kab")
- english: clearly English, no Hindi words

Return ONLY valid JSON, no explanation, no markdown.
"""


def classify_and_route(state: Dict[str, Any]) -> Dict[str, Any]:
    """
    Light LLM call to classify the query type and detect language.
    Uses the fastest available model since this is just classification.
    """
    user_query = state["user_query"]

    classify_messages = [{"role": "user", "content": user_query}]
    raw = _llm_manager.generate(
        system_prompt=CLASSIFY_SYSTEM,
        messages=classify_messages,
        max_tokens=80,
        temperature=0.0,
    )

    # Parse the JSON response (with fallback)
    try:
        # Strip markdown code fences if present
        clean = raw.strip().strip("```json").strip("```").strip()
        parsed = json.loads(clean)
        query_type = parsed.get("query_type", "out_of_scope")
        language_style = parsed.get("language_style", "english")
    except (json.JSONDecodeError, AttributeError):
        logger.warning(f"Classification parse failed on: {raw!r} — falling back to defaults")
        query_type = "product_info"
        language_style = "english"

    logger.info(f"Classified as: {query_type} | Language: {language_style}")

    return {
        "query_type": query_type,
        "detected_language_style": language_style,
    }


# ─── NODE 2: retrieve_data ────────────────────────────────────────────────────

def retrieve_data(state: Dict[str, Any]) -> Dict[str, Any]:
    """
    Fetch relevant data from the DB based on query_type.
    Uses pre-built retriever functions; falls back to raw SQL only if needed.
    """
    query_type    = state.get("query_type", "")
    user_query    = state.get("user_query", "").lower()
    retrieved     = ""

    if query_type == "product_info":
        # Try to find a specific product; fall back to listing all
        keywords = ["traditional", "jaggery", "elaichi", "cardamom", "coconut", "gud", "cheeni"]
        matched = next((kw for kw in keywords if kw in user_query), None)
        if matched:
            retrieved = get_product_by_name(matched)
            if "No product found" in retrieved:
                retrieved = get_all_products()
        else:
            retrieved = get_all_products()

        # Also append reviews for context
        retrieved += "\n\n=== CUSTOMER REVIEWS ===\n" + get_reviews()

    elif query_type == "pricing":
        retrieved = get_all_products()   # variants & prices are embedded in products

    elif query_type == "faq_policy":
        # Figure out which FAQ category is most relevant
        if any(w in user_query for w in ["return", "refund", "damage", "broken", "support", "help"]):
            retrieved = get_faqs("Returns")
        elif any(w in user_query for w in ["ship", "delivery", "cod", "payment", "pay", "charge"]):
            retrieved = get_faqs("Payment")
        elif any(w in user_query for w in ["order", "gift", "place"]):
            retrieved = get_faqs("Ordering")
        elif any(w in user_query for w in ["product", "quality", "shelf", "store", "preserve"]):
            retrieved = get_faqs("Product")
        else:
            retrieved = get_faqs()   # all FAQs

        # Always include company contact info for FAQ responses
        retrieved += "\n\n=== CONTACT INFO ===\n" + get_company_info()

    elif query_type == "order_tracking":
        # No live order data in demo — fetch the tracking page URL + contact info
        pages = get_site_pages()
        contact = get_company_info()
        retrieved = (
            "=== ORDER TRACKING INFO ===\n"
            "This demo does not have access to live order data.\n"
            "Direct the customer to:\n"
            + pages + "\n\n" + contact
        )

    elif query_type == "out_of_scope":
        retrieved = get_company_info()

    # For greeting_smalltalk: no retrieval needed (will be handled by generate_response)

    return {"retrieved_data": retrieved}


# ─── NODE 3: generate_response ────────────────────────────────────────────────

def generate_response(state: Dict[str, Any]) -> Dict[str, Any]:
    """
    Main LLM call that produces the final user-facing response.
    Receives the system prompt (with injected retrieved data) + conversation history.
    """
    retrieved_data    = state.get("retrieved_data", "")
    language_style    = state.get("detected_language_style", "english")
    query_type        = state.get("query_type", "")
    messages          = state.get("messages", [])

    # Inject language hint into the system prompt
    lang_hint = {
        "hindi": "⚠️ REPLY IN HINDI (Devanagari script) — the user wrote in Hindi.",
        "hinglish": "⚠️ REPLY IN HINGLISH (Roman script, casual Hindi-English mix) — the user wrote in Hinglish.",
        "english": "Reply in English.",
    }.get(language_style, "Reply in English.")

    sys_prompt = build_system_prompt(retrieved_data) + f"\n\n{lang_hint}"

    # For smalltalk, we don't need context — just respond warmly
    if query_type == "greeting_smalltalk":
        sys_prompt = (
            f"You are Swad Bot 🍪 — friendly AI assistant for Shuddh Swad, "
            f"an authentic Bihari Thekua snack brand. Be warm and brief.\n{lang_hint}"
        )

    plain_messages = _to_plain_messages(messages)
    if not plain_messages:
        # Safety fallback
        plain_messages = [{"role": "user", "content": state.get("user_query", "")}]

    response_text = _llm_manager.generate(
        system_prompt=sys_prompt,
        messages=plain_messages,
        max_tokens=512,
        temperature=0.7,
    )

    return {
        "final_response": response_text,
        "llm_provider_used": _llm_manager.last_used,
    }


# ─── NODE 4: format_and_guard ────────────────────────────────────────────────

WHATSAPP_LINK = "https://wa.me/918016380734"
WEBSITE_LINK  = "https://shuddhswad.shop"
TRACK_LINK    = "https://shuddhswad.shop/a/track"


def format_and_guard(state: Dict[str, Any]) -> Dict[str, Any]:
    """
    Post-processing pass:
    (a) Appends relevant action links when appropriate.
    (b) Keeps the tone warm and concise.
    (c) For order tracking: ensures the tracking URL is present.
    Modifies final_response and appends it to the message history.
    """
    response    = state.get("final_response", "")
    query_type  = state.get("query_type", "")
    language    = state.get("detected_language_style", "english")

    # ── Append tracking link for order queries ────────────────────────────
    if query_type == "order_tracking" and TRACK_LINK not in response:
        suffix = {
            "hindi": f"\n\n📦 अपना ऑर्डर ट्रैक करें: {TRACK_LINK}",
            "hinglish": f"\n\n📦 Track karo yahan: {TRACK_LINK}",
            "english": f"\n\n📦 Track your order here: {TRACK_LINK}",
        }.get(language, f"\n\n📦 Track your order here: {TRACK_LINK}")
        response += suffix

    # ── Append WhatsApp nudge for support/damage/return queries ───────────
    if query_type in ("faq_policy",) and WHATSAPP_LINK not in response:
        if any(w in response.lower() for w in ["contact", "whatsapp", "support", "call"]):
            pass   # already mentioned — don't add duplicate
        else:
            suffix = {
                "hindi": f"\n\n💬 WhatsApp पर बात करें: {WHATSAPP_LINK}",
                "hinglish": f"\n\n💬 WhatsApp karo: {WHATSAPP_LINK}",
                "english": f"\n\n💬 Chat with us on WhatsApp: {WHATSAPP_LINK}",
            }.get(language, f"\n\n💬 Chat on WhatsApp: {WHATSAPP_LINK}")
            response += suffix

    # ── Append buy link for product / pricing queries ─────────────────────
    if query_type in ("product_info", "pricing") and WEBSITE_LINK not in response:
        suffix = {
            "hindi": f"\n\n🛒 ऑर्डर करें: {WEBSITE_LINK}",
            "hinglish": f"\n\n🛒 Order karo: {WEBSITE_LINK}",
            "english": f"\n\n🛒 Order now: {WEBSITE_LINK}",
        }.get(language, f"\n\n🛒 Order now: {WEBSITE_LINK}")
        response += suffix

    # ── Ensure response is never empty ────────────────────────────────────
    if not response.strip():
        response = (
            "Hmm, I didn't get that quite right 😅 "
            "Can you rephrase? Or reach us on WhatsApp: " + WHATSAPP_LINK
        )

    # ── Update message history with the final AI response ─────────────────
    new_ai_message = AIMessage(content=response)

    return {
        "final_response": response,
        "messages": [new_ai_message],  # will be appended via Annotated[List, operator.add]
    }
