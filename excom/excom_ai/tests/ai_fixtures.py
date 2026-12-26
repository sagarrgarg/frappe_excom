"""AI fixtures for excom's tests (2026-12-14: excom calls AI through excom_ai.llm on Frappe Flow, not ai_interface).

The names are the ones the tests used from ai_interface, so they read the same: make_provider makes a Frappe Flow
Model named after it, make_provider_type puts a scripted adapter in place of Flow's model layer for every call, settings_for_test
makes that model the default, ScriptedAdapter answers from a script keyed by the model's base URL label ("main" by
default), answer() builds one scripted answer. Nothing here touches the network.
"""

import json
from typing import ClassVar

import frappe
from frappe.flow.lib.model import clear_enabled_cache

from excom.excom_ai.llm.base import BaseProvider, ProviderResponse

PREFIX = "_T"
ADAPTER = "excom.excom_ai.tests.ai_fixtures.ScriptedAdapter"


class ScriptedAdapter(BaseProvider):
	"""Answers from a script: a list of responses or exceptions, per base URL label."""

	FEATURES = frozenset({"system", "json", "tools", "server_tools", "cache", "effort"})
	script: ClassVar[dict] = {}
	seen: ClassVar[list] = []

	def chat(self, *a, **k):
		raise NotImplementedError

	def vision(self, *a, **k):
		raise NotImplementedError

	def fetch_models(self, *a, **k):
		return []

	def complete(self, request, credential="", auth_type="API Key", api_base_url="", timeout=120, **kwargs):
		key = (api_base_url or "main").removeprefix("https://").removesuffix(".test")
		ScriptedAdapter.seen.append((key, json.loads(json.dumps(request.messages, default=str)), request))
		item = ScriptedAdapter.script[key].pop(0)
		if isinstance(item, Exception):
			raise item
		return item

	def tool_results_message(self, results):
		return {"role": "user", "content": [{"tool_result": r["id"], "content": r["content"], "is_error": r["is_error"]}
											for r in results]}  # fmt: skip


def answer(text="", calls=None, stop="end_turn", cache_read=0, cache_write=0, cost=0.0092):
	"""A scripted answer; `cost` is what Flow would price it at (USD)."""
	return ProviderResponse(
		raw_response={"cost_usd": cost},
		content=text,
		input_tokens=1000,
		output_tokens=100,
		model="m-1",
		stop_reason=stop,
		tool_calls=calls or [],
		cache_read_tokens=cache_read,
		cache_write_tokens=cache_write,
		assistant_message={"role": "assistant", "content": text or "(tool call)"},
	)


def make_provider_type(name=None, adapter_path=None, **overrides):
	"""The scripted adapter (a dotted path) every excom AI call goes through."""
	frappe.flags.excom_llm_adapter = adapter_path or ADAPTER
	return frappe._dict(name=name, adapter_path=frappe.flags.excom_llm_adapter)


def make_provider(name, type_name=None, models=None, api_base_url=None, enabled=1, **overrides):
	"""A Flow Model named `name` (on the first model id of `models`), its base URL the script's label."""
	spec = (models or [{}])[0]
	model_id = spec.get("model_id") or "gpt-4o-mini"
	if "/" not in model_id:
		model_id = f"openai/{model_id}"
	if not frappe.db.exists("Flow Provider", "openai"):
		frappe.get_doc({"doctype": "Flow Provider", "provider": "openai", "api_key": "sk-test-not-a-real-key",
						"enabled": 1}).insert(ignore_permissions=True)  # fmt: skip
	if api_base_url and not api_base_url.startswith(("http://", "https://")):
		api_base_url = f"https://{api_base_url}.test"
	if frappe.db.exists("Flow Model", name):
		frappe.delete_doc("Flow Model", name, force=True, ignore_permissions=True)
	doc = frappe.get_doc({"doctype": "Flow Model", "title": name, "model_id": model_id,
						  "enabled": int(bool(enabled and spec.get("enabled", 1))), "base_url": api_base_url,
						  "api_key": "sk-test-not-a-real-key"}).insert(ignore_permissions=True)  # fmt: skip
	clear_enabled_cache()
	return doc


def settings_for_test(default_provider=None, default_model=None, **overrides):
	"""Make the Flow Model `default_provider` the one excom's calls use. Returns an empty settings dict (tests used
	to patch AI Settings with it; nothing reads that now)."""
	frappe.flags.excom_llm_default_model = default_provider
	return frappe._dict(overrides)


def drop_provider(name):
	"""Remove a Flow Model made by make_provider and the test flags."""
	if name and frappe.db.exists("Flow Model", name):
		frappe.delete_doc("Flow Model", name, force=True, ignore_permissions=True)
	cleanup()


def cleanup():
	frappe.flags.excom_llm_adapter = None
	frappe.flags.excom_llm_default_model = None
	clear_enabled_cache()
