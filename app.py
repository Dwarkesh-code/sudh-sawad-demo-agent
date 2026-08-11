"""
app.py — Shuddh Swad AI Assistant (Streamlit UI)
Single-page chat interface powered by LangGraph + Groq + Gemini.
"""

import os
import sys
import logging
import streamlit as st
from langchain_core.messages import HumanMessage

# ─── Path setup (so relative imports work in both local + Streamlit Cloud) ───
sys.path.insert(0, os.path.dirname(__file__))

# ─── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

# ─── Load secrets from .env (local) or st.secrets (Streamlit Cloud) ──────────
def load_secrets():
    """
    Load API keys.  On Streamlit Cloud, st.secrets is populated from the
    Secrets manager UI.  Locally, python-dotenv loads the .env file.
    Always prefer st.secrets > .env > existing env vars.
    """
    # Try Streamlit secrets first (available on Streamlit Cloud)
    try:
        if "GROQ_API_KEY" in st.secrets:
            os.environ["GROQ_API_KEY"] = st.secrets["GROQ_API_KEY"]
        if "GEMINI_API_KEY" in st.secrets:
            os.environ["GEMINI_API_KEY"] = st.secrets["GEMINI_API_KEY"]
    except Exception:
        pass

    # Fall back to .env for local development
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
    except ImportError:
        pass


load_secrets()

# ─── Streamlit page config (must be first st call) ───────────────────────────
st.set_page_config(
    page_title="Shuddh Swad — AI Assistant",
    page_icon="🍪",
    layout="centered",
    initial_sidebar_state="expanded",
)

# ─── Custom CSS ───────────────────────────────────────────────────────────────
st.markdown("""
<style>
/* Brand accent colour: warm saffron / jaggery tone */
:root {
    --accent: #d4822a;
    --accent-light: #f5c97a;
    --bg-dark: #1a0f00;
}

/* Sidebar branding */
[data-testid="stSidebar"] {
    background: linear-gradient(160deg, #2a1500 0%, #1a0f00 100%);
}
[data-testid="stSidebar"] h1,
[data-testid="stSidebar"] h2,
[data-testid="stSidebar"] h3,
[data-testid="stSidebar"] p,
[data-testid="stSidebar"] li,
[data-testid="stSidebar"] .stMarkdown {
    color: #f5c97a !important;
}

/* Chat input */
.stChatInput input {
    border-radius: 12px !important;
    border: 1.5px solid #d4822a !important;
}

/* User bubble */
[data-testid="stChatMessageUser"] {
    background: linear-gradient(135deg, #3a1f00, #5c3000) !important;
    border-radius: 14px 14px 4px 14px !important;
}

/* Assistant bubble */
[data-testid="stChatMessageAssistant"] {
    background: linear-gradient(135deg, #1a1a2e, #16213e) !important;
    border-left: 3px solid #d4822a !important;
    border-radius: 4px 14px 14px 14px !important;
}

/* Spinner */
.stSpinner > div { border-top-color: #d4822a !important; }

/* Footer */
.footer-caption {
    font-size: 0.7rem;
    color: #888;
    text-align: center;
    margin-top: 1.5rem;
    padding: 0.5rem;
    border-top: 1px solid #333;
}
</style>
""", unsafe_allow_html=True)


# ─── Cached initialisation (runs once per session) ───────────────────────────

@st.cache_resource(show_spinner="🔧 Setting up Shuddh Swad AI…")
def initialise():
    """Build the DB, wire up the LLM manager, and compile the graph."""
    # 1. Ensure database exists
    from setup_db import ensure_database
    db_path = ensure_database()

    # 2. Set DB path for retrievers
    from db.retrievers import set_db_path
    set_db_path(db_path)

    # 3. Create LLM fallback manager
    from llm.fallback_manager import LLMFallbackManager
    llm_manager = LLMFallbackManager()

    # 4. Inject manager into nodes
    from graph.nodes import set_llm_manager
    set_llm_manager(llm_manager)

    # 5. Compile LangGraph
    from graph.build_graph import build_graph
    graph = build_graph()

    return graph, llm_manager


graph, llm_manager = initialise()


# ─── Session state ────────────────────────────────────────────────────────────

if "messages" not in st.session_state:
    st.session_state.messages = []         # list of LangChain BaseMessage objects
if "last_model" not in st.session_state:
    st.session_state.last_model = "—"
if "chat_history" not in st.session_state:
    st.session_state.chat_history = []     # list of (role, text) for display only


# ─── Sidebar ──────────────────────────────────────────────────────────────────

with st.sidebar:
    st.image(
        "https://shuddhswad.shop/cdn/shop/files/Coconut_Suji_Thekua_Front_1.jpg?v=1782161158",
        width=180,
    )
    st.markdown("## 🍪 Shuddh Swad")
    st.markdown("**Pure · Authentic · Traditional**")
    st.divider()

    st.markdown("""
### About This Demo

This is a live AI customer support agent built for **Shuddh Swad**, 
an authentic Bihari Thekua snack brand.

**You can ask about:**
- 🛒 Products & pricing
- 📦 Shipping & delivery
- 🔄 Returns & refunds
- 🌐 Where to buy
- 👋 Anything about the brand!

**Supports:** English, Hindi (हिंदी), Hinglish
""")

    st.divider()

    st.markdown("### 🤖 Last Response Via")
    model_badge = st.empty()
    model_badge.info(st.session_state.last_model)

    st.divider()

    st.markdown("""
**Quick links:**
- [🏠 Website](https://shuddhswad.shop)
- [💬 WhatsApp](https://wa.me/918016380734)
- [📦 Track Order](https://shuddhswad.shop/a/track)
- [📸 Instagram](https://www.instagram.com/shuddhswad49)
""")

    if st.button("🗑️ Clear Chat", use_container_width=True):
        st.session_state.messages = []
        st.session_state.chat_history = []
        st.session_state.last_model = "—"
        st.rerun()


# ─── Main chat area ───────────────────────────────────────────────────────────

st.markdown(
    "<h1 style='text-align:center; color:#d4822a;'>🍪 Shuddh Swad AI Assistant</h1>",
    unsafe_allow_html=True,
)
st.markdown(
    "<p style='text-align:center; color:#aaa; margin-top:-12px;'>"
    "Your friendly guide to authentic Bihari Thekua</p>",
    unsafe_allow_html=True,
)

# Render existing chat history
for role, text in st.session_state.chat_history:
    with st.chat_message(role):
        st.markdown(text)

# Welcome message (shown only on fresh start)
if not st.session_state.chat_history:
    with st.chat_message("assistant"):
        welcome = (
            "Namaste! 🙏 I'm **Swad Bot**, your guide to all things **Shuddh Swad** 🍪\n\n"
            "Ask me about our traditional Thekua, pricing, shipping, or anything else. "
            "I understand **English, Hindi, और Hinglish** too!\n\n"
            "Try: *\"What flavours do you have?\"* or *\"Thekua ka price kya hai?\"*"
        )
        st.markdown(welcome)


# ─── Chat input & processing ──────────────────────────────────────────────────

if user_input := st.chat_input("Ask anything about Shuddh Swad…"):

    # Show user message immediately
    with st.chat_message("user"):
        st.markdown(user_input)
    st.session_state.chat_history.append(("user", user_input))

    # Add to LangChain message history
    st.session_state.messages.append(HumanMessage(content=user_input))

    # Run LangGraph
    with st.chat_message("assistant"):
        with st.spinner("Thinking…"):
            try:
                result = graph.invoke(
                    {
                        "messages":    st.session_state.messages,
                        "user_query":  user_input,
                        # These will be filled by the nodes:
                        "detected_language_style": "",
                        "query_type":              "",
                        "retrieved_data":          "",
                        "final_response":          "",
                        "llm_provider_used":       "",
                    }
                )
                answer = result.get("final_response", "I'm sorry, I ran into a problem. Please try again.")
                provider = result.get("llm_provider_used", "unknown")

                # Update state with the NEW messages list from the graph result
                # (format_and_guard appended the AIMessage)
                st.session_state.messages = result.get("messages", st.session_state.messages)
                st.session_state.last_model = provider

            except Exception as e:
                answer = (
                    f"⚠️ Something went wrong: {str(e)[:200]}\n\n"
                    "Please try again or contact us on "
                    "[WhatsApp](https://wa.me/918016380734)."
                )
                provider = "error"

        st.markdown(answer)

    st.session_state.chat_history.append(("assistant", answer))

    # Update sidebar model badge without full rerun
    model_badge.info(st.session_state.last_model)


# ─── Footer ──────────────────────────────────────────────────────────────────

st.markdown(
    "<div class='footer-caption'>"
    "Powered by <strong>Shuddh Swad</strong> business data · "
    "<strong>LangGraph</strong> · <strong>Groq</strong> + <strong>Gemini</strong> fallback<br>"
    "Demo built for client pitch · Data scraped 2026-08-11"
    "</div>",
    unsafe_allow_html=True,
)
