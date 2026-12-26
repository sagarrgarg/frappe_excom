"""A Frappe Flow Model as excom's AI call target (2026-12-14: excom calls AI through Frappe Flow, not AI Interface).

Flow owns the providers, the models and the keys (Flow Provider, Flow Model). A target is a Flow Model by name: its
model id, key, base, API and params come from Flow (`model_config`: the model's own, else its provider's), its vendor
from the model id ("anthropic/claude-…" -> anthropic). Capabilities come from Flow's bundled model catalog
(flow_harness); a model the catalog does not know is allowed. Cost is Flow's, in USD (flow_provider.py). Nothing
here needs LiteLLM, which Frappe 16.68 removed.
"""

from dataclasses import dataclass

import frappe
from frappe import _

PROVIDER_TYPE = "Flow"
CURRENCY = "USD"


class RoutingError(frappe.ValidationError):
	pass


@dataclass
class Target:
	name: str  # the Flow Model's name
	model_id: str  # its model id, as Flow's harness takes it ("openai/gpt-…")
	vendor: str
	api_key: str | None
	api_base_url: str
	api: str | None = None  # a custom provider's API (Frappe 16.68); None on a built-in provider
	params: dict | None = None  # the Flow Model's own request params
	provider_type: str = PROVIDER_TYPE
	currency: str = CURRENCY

	def get_credential(self) -> tuple[str, str]:
		return self.api_key or "", "API Key"

	def record_health(self, ok: bool = True, error: str | None = None) -> None:
		"""A model's health is Flow's concern now; kept so the call path reads the same."""


def target(model: str) -> Target:
	"""The Flow Model `model` ready to call: credentials, route and vendor. Refused when it is missing or disabled."""
	if not model or not frappe.db.exists("Flow Model", model):
		frappe.throw(_("Flow Model {0} does not exist. Add it in the desk (Flow Model) or pick another.").format(model),
					 exc=RoutingError)  # fmt: skip
	if not frappe.db.get_value("Flow Model", model, "enabled"):
		frappe.throw(_("Flow Model {0} is disabled.").format(model), exc=RoutingError)
	from frappe.flow.lib.model import model_config

	config = model_config(model, check_permission=False)
	return Target(name=model, model_id=config["model"], vendor=(config["model"].partition("/")[0] or "custom"),
				  api_key=config.get("api_key"), api_base_url=config.get("api_base") or "", api=config.get("api"),
				  params=config.get("model_params") or None)  # fmt: skip


def capable(model: Target, req: dict) -> bool:
	"""Whether the model can serve a call needing `req` ({vision, tools, min_context}), by Flow's bundled model
	catalog; what the catalog does not know (a model it does not list, tool use, which it does not record) is
	trusted to the configuration."""
	from flow_harness.model import catalog

	if req.get("vision") and catalog.model_supports_images(model.model_id) is False:
		return False
	window = catalog.model_limits(model.model_id)[0]
	if req.get("min_context") and window and window < req["min_context"]:
		return False
	return True


def enabled_models() -> list[str]:
	"""Every enabled chat (not embedding) Flow Model, oldest first."""
	return frappe.get_all("Flow Model", filters={"enabled": 1, "embedding": 0}, pluck="name", order_by="creation asc")


def default_model() -> str | None:
	"""The model a call uses when it names none: Excom AI Settings' default, else the model of Frappe Flow's own
	Assistant agent, else the first enabled chat Flow Model. None when Flow has no model."""
	if not frappe.db.exists("DocType", "Flow Model"):
		return None
	forced = frappe.flags.excom_llm_default_model  # tests (tests/ai_fixtures.settings_for_test)
	if forced and frappe.db.exists("Flow Model", forced):
		return forced
	chosen = frappe.db.get_single_value("Excom AI Settings", "default_model")
	if chosen and frappe.db.exists("Flow Model", chosen):
		return chosen
	assistant = frappe.db.get_value("Flow Agent", {"title": ["in", ["Assistant", "frappe/Assistant"]]}, "model") \
		if frappe.db.exists("DocType", "Flow Agent") else None
	if assistant and frappe.db.get_value("Flow Model", assistant, "enabled"):
		return assistant
	models = enabled_models()
	return models[0] if models else None
