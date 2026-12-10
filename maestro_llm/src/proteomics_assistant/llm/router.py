"""LLM-based intent classification: chat, a SpeCollate search, or a ProteoRift search.

This is intentionally the only thing the LLM decides. The actual search invocation
is fixed Python code (see specollate_runner.py and proteorift_runner.py); the model
never writes or runs that code itself.
"""

from typing import Literal

from proteomics_assistant.llm.ollama_client import ROUTER_SYSTEM_PROMPT, chat_once

HISTORY_WINDOW = 6
# The reply is one word (CHAT / SPECOLLATE / PROTEORIFT, a few tokens); a cap keeps a model that
# starts rambling from holding the single Ollama slot. Only the first word is parsed anyway.
ROUTER_NUM_PREDICT = 8

SearchIntent = Literal["chat", "specollate", "proteorift"]


def _parse_intent(reply: str) -> SearchIntent:
    """Map the model's one-word reply to an intent. Anything unclear falls back to chat, never to a search."""
    word = reply.strip().upper().split()[0] if reply.strip() else ""
    word = word.strip(".,:;!\"'")
    if word == "PROTEORIFT":
        return "proteorift"
    if word == "SPECOLLATE":
        return "specollate"
    return "chat"


def classify_search_intent(user_message: str, history: list[dict], should_stop=None) -> SearchIntent:
    recent = history[-HISTORY_WINDOW:]
    context_text = "\n".join(f"{m['role']}: {m['content']}" for m in recent) or "(empty)"

    prompt = (
        f"Recent message context:\n{context_text}\n\n"
        f'New user message: "{user_message}"\n\n'
        "Classify the new user message as CHAT, SPECOLLATE, or PROTEORIFT."
    )
    messages = [
        {"role": "system", "content": ROUTER_SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]
    return _parse_intent(chat_once(messages, should_stop=should_stop, num_predict=ROUTER_NUM_PREDICT))
