"""LocalMind Streamlit UI. M0: system status only."""

import streamlit as st

from api_client import ApiError, LocalMindApi

st.set_page_config(page_title="LocalMind", layout="wide")
st.title("LocalMind")
st.caption("Local-first assistant · M0 skeleton")

api = LocalMindApi()

try:
    status = api.health()
except ApiError as exc:
    st.error(f"API is not running. Start it with `scripts\\run_api.ps1`.\n\n{exc}")
    st.stop()

col_api, col_ollama, col_chat, col_embed = st.columns(4)
col_api.metric("API", status["status"])
col_ollama.metric("Ollama", status["ollama"])
col_chat.metric("Chat model", "ready" if status["chat_model_available"] else "missing")
col_embed.metric("Embed model", "ready" if status["embed_model_available"] else "missing")

if status["ollama"] == "down":
    st.warning("Ollama is not reachable. Start the Ollama app, then reload this page.")
elif not (status["chat_model_available"] and status["embed_model_available"]):
    st.warning("A configured model is missing. Pull it with `ollama pull <model>`.")
