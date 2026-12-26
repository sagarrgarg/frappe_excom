"""Excom's AI calls, on Frappe Flow's models (Flow Provider keys, Flow Models), through Flow's own model layer
(flow_provider; no LiteLLM, which Frappe 16.68 removed). Since 2026-12-14 excom no longer depends on the ai_interface
app. `run` is the full request (chat.py); `models` resolves Flow Models."""

from excom.excom_ai.llm.chat import AIRefused, AIRequestFailed, adapter, ready, run
from excom.excom_ai.llm.models import RoutingError, default_model

__all__ = ["AIRefused", "AIRequestFailed", "RoutingError", "adapter", "default_model", "ready", "run"]
