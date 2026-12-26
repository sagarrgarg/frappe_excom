"""One full AI request for excom, on Frappe Flow's models (2026-12-14, replaces ai_interface's chat.run).

    from excom.excom_ai import llm

    result = llm.run(
        system=[{"text": PERSONA, "cache": True}],
        prompt=task_text,                 # or messages=[...]
        output_schema=REPLY_SCHEMA,       # the answer is parsed and validated; one repair turn
        tools=[{"name": ..., "input_schema": ..., "run": fn, "tier": "read"}],
        effort="high",
        model=None,                       # a Flow Model; blank: Excom AI Settings' default, then Flow's
    )
    result.data, result.text, result.usage.cost (USD), result.model

The model is a Flow Model (keys in Flow Provider / Flow Model), reached through Flow's own model layer (flow_provider,
the harness Flow's chat uses; no LiteLLM, which Frappe 16.68 removed). When the call names no model
and the first one fails with a retryable error (rate limit, timeout, 5xx), the next enabled Flow Model is tried. Tool
calls are run and answered, at most `max_steps` turns. Nothing is logged here: the caller keeps what it needs (the
runner puts the cost on the Excom AI Task). Synchronous: call it from a background job.
"""

from __future__ import annotations

import json
import re
import time

import frappe
from frappe import _

from excom.excom_ai.llm import models
from excom.excom_ai.llm.base import CompletionRequest, ProviderRefusal

DEFAULT_MAX_STEPS = 6
DEFAULT_MAX_TOKENS = 16000
TIMEOUT = 120
TOOL_RESULT_LIMIT = 20000  # characters of one tool result sent back to the model
TIERS = ("read", "draft", "communicate", "paid")
RETRYABLE = {"Rate Limit", "Timeout", "Server Error"}


class AIRequestFailed(frappe.ValidationError):
	error_type = ""


class AIRefused(AIRequestFailed):
	pass


def adapter():
	"""The one adapter (Frappe Flow's model layer). A test may name another in frappe.flags.excom_llm_adapter (a
	dotted path)."""
	if frappe.flags.excom_llm_adapter:
		return frappe.get_attr(frappe.flags.excom_llm_adapter)()
	from excom.excom_ai.llm.flow_provider import FlowProvider

	return FlowProvider()


def run(
	messages: list | None = None,
	*,
	prompt: str | None = None,
	system=None,
	output_schema: dict | None = None,
	tools: list | None = None,
	allowed_tiers: tuple = ("read",),
	max_steps: int = DEFAULT_MAX_STEPS,
	time_budget: int | None = None,
	effort: str | None = None,
	cache_ttl: str = "5m",
	model: str | None = None,
	max_tokens: int | None = None,
	user: str | None = None,
	**attribution,
) -> frappe._dict:
	"""Run one request to the end. `attribution` (calling_app, action, reference_doctype, reference_name, …) is handed
	to tools as their context."""
	user = user or frappe.session.user
	system_blocks = _system_blocks(system)
	convo = _conversation(messages, prompt)
	client_tools, server_tools = _resolve_tools(tools or [], user, allowed_tiers)
	chain = _chain(model, needs_tools=bool(client_tools or server_tools))
	state = frappe._dict(user=user, attribution=attribution, started=time.time(),
						 usage=frappe._dict(input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0,
											cost=0.0, base_cost=0.0))  # fmt: skip
	request = CompletionRequest(messages=list(convo), model="", max_tokens=int(max_tokens or DEFAULT_MAX_TOKENS),
								system=system_blocks, output_schema=output_schema,
								tools=[_wire_tool(t) for t in client_tools] + server_tools, effort=effort,
								cache_ttl=cache_ttl)  # fmt: skip
	runners = {t["name"]: t for t in client_tools}
	tool_log = []

	response, pinned = _first_turn(chain, request, state)
	ad = adapter()
	turns = 1
	while response.tool_calls or response.stop_reason == "pause_turn":
		if turns >= max_steps:
			raise AIRequestFailed(_("Stopped after {0} turns: the model kept calling tools.").format(turns))
		if time_budget and time.time() - state.started > time_budget:
			raise AIRequestFailed(_("Stopped: the time budget of {0} seconds ran out.").format(time_budget))
		if not response.tool_calls:
			_append(request.messages, response.assistant_message)
			response = _turn(pinned, request, state)
			turns += 1
			continue
		results = []
		for call in response.tool_calls:
			content, is_error = _run_tool(runners.get(call.name), call, user, state)
			tool_log.append({"name": call.name, "input": call.input, "is_error": is_error, "result": content[:500]})
			results.append({"id": call.id, "name": call.name, "content": content, "is_error": is_error})
		_append(request.messages, response.assistant_message)
		_append(request.messages, ad.tool_results_message(results))
		response = _turn(pinned, request, state)
		turns += 1

	text = response.content or ""
	data = None
	if output_schema:
		data, problem = _parse_json(text, output_schema)
		if problem:
			_append(request.messages, response.assistant_message or {"role": "assistant", "content": text})
			request.messages.append({"role": "user", "content": "Your reply did not match the required JSON schema: "
									 f"{problem}. Reply again with only the corrected JSON."})  # fmt: skip
			response = _turn(pinned, request, state)
			text = response.content or ""
			data, problem = _parse_json(text, output_schema)
			if problem:
				raise AIRequestFailed(_("The answer was not valid JSON for the schema: {0}").format(problem))

	return frappe._dict(text=text, data=data, stop_reason=response.stop_reason, provider=pinned.vendor,
						model=pinned.name, log=None, logs=[], tool_calls=tool_log, usage=state.usage)  # fmt: skip


def ready() -> bool:
	"""Whether a model is there to call (Frappe Flow installed, a model enabled)."""
	return bool(models.default_model())


# ---------------------------------------------------------------- the model chain


def _chain(model: str | None, needs_tools: bool = False) -> list:
	"""The model named (only it), else the default then every other enabled chat Flow Model, as call targets."""
	if model:
		names = [model]
	else:
		first = models.default_model()
		if not first:
			frappe.throw(_("No AI model is set up: add a Flow Provider with an API key and a Flow Model "
						   "(Frappe Flow), or choose one in Excom AI Settings."), exc=models.RoutingError)  # fmt: skip
		names = [first] + [m for m in models.enabled_models() if m != first]
	chain, reasons = [], []
	for name in names:
		try:
			target = models.target(name)
		except models.RoutingError as e:
			reasons.append(str(e))
			continue
		if needs_tools and not models.capable(target, {"tools": True}):
			reasons.append(_("{0} does not use tools.").format(name))
			continue
		chain.append(target)
	if not chain:
		frappe.throw(_("No model can serve this call.") + "<br><br>" + "<br>".join(reasons), exc=models.RoutingError)
	return chain


def _first_turn(chain, request, state):
	"""Walk the chain: move on only for retryable failures."""
	for index, target in enumerate(chain):
		try:
			return _turn(target, request, state), target
		except AIRequestFailed as e:
			if index == len(chain) - 1 or e.error_type not in RETRYABLE:
				raise
	raise AIRequestFailed(_("No model answered."))


def _turn(target, request, state):
	"""One model call. Raises AIRequestFailed (with .error_type) on failure."""
	request.model = target.model_id
	try:
		credential, auth_type = target.get_credential()
		response = adapter().complete(request, credential=credential, auth_type=auth_type,
									  api_base_url=target.api_base_url or "", timeout=TIMEOUT, api=target.api,
									  params=target.params)  # fmt: skip
	except Exception as e:
		error_type = "Refused" if isinstance(e, ProviderRefusal) else _classify(e)
		failure = (AIRefused if error_type == "Refused" else AIRequestFailed)(f"[{target.name}] {error_type}: {e!s}")
		failure.error_type = error_type
		raise failure from e
	if response.stop_reason == "max_tokens" and not response.tool_calls:
		failure = AIRequestFailed(_("The answer was cut off at max_tokens; raise max_tokens for this call."))
		failure.error_type = "Invalid Response"
		raise failure
	cost = float((response.raw_response or {}).get("cost_usd") or 0)
	u = state.usage
	u.input_tokens += response.input_tokens
	u.output_tokens += response.output_tokens
	u.cache_read_tokens += response.cache_read_tokens
	u.cache_write_tokens += response.cache_write_tokens
	u.cost += cost
	u.base_cost += cost  # USD: excom's AI budgets are in USD since 2026-12-14
	if isinstance(frappe.flags.excom_llm_meter, list):  # evals.run_set counts what a pass over the set costs
		frappe.flags.excom_llm_meter.append(cost)
	return response


def _classify(e: Exception) -> str:
	status = getattr(e, "status_code", None)
	if status in (401, 403):
		return "Auth"
	if status == 429:
		return "Rate Limit"
	if status in (408, 504) or "timeout" in type(e).__name__.lower() or "timed out" in str(e).lower():
		return "Timeout"
	if status and status >= 500:
		return "Server Error"
	if status and 400 <= status < 500:
		return "Bad Request"
	return "Unknown"


# ---------------------------------------------------------------- tools


def _resolve_tools(tools, user, allowed_tiers):
	client, server = [], []
	for t in tools:
		if isinstance(t, dict) and t.get("type"):
			server.append(t)
			continue
		if not isinstance(t, dict):
			frappe.throw(_("An AI tool must be a dict with a run function: {0}").format(t))
		spec = dict(t)
		tier = spec.get("tier", "read")
		if tier not in TIERS:
			frappe.throw(_("AI tool {0} has an unknown tier {1}").format(spec.get("name"), tier))
		if tier not in allowed_tiers:
			frappe.throw(_("AI tool {0} is a '{1}' tool, not allowed in this run").format(spec.get("name"), tier))
		permitted = spec.get("permitted")
		if permitted and not permitted(user):
			frappe.throw(_("{0} may not use the AI tool {1}").format(user, spec.get("name")), frappe.PermissionError)
		if not callable(spec.get("run")):
			frappe.throw(_("AI tool {0} has no run function").format(spec.get("name")))
		client.append(spec)
	return client, server


def _wire_tool(spec):
	return {"name": spec["name"], "description": spec.get("description", ""),
			"input_schema": spec.get("input_schema") or {"type": "object", "properties": {}},
			"strict": bool(spec.get("strict"))}  # fmt: skip


def _run_tool(spec, call, user, state):
	"""Run one tool call. Errors go back to the model as an error result, not up the stack."""
	if not spec:
		return f"Unknown tool: {call.name}", True
	try:
		result = spec["run"](call.input or {}, frappe._dict(user=user, **state.attribution))
	except Exception as e:
		frappe.log_error(title=f"AI tool {call.name} failed", message=frappe.get_traceback())
		return f"Error: {e!s}"[:TOOL_RESULT_LIMIT], True
	if not isinstance(result, str):
		result = json.dumps(result, default=str, ensure_ascii=False)
	return result[:TOOL_RESULT_LIMIT], False


# ---------------------------------------------------------------- input and output


def _system_blocks(system) -> list:
	if not system:
		return []
	if isinstance(system, str):
		return [{"text": system, "cache": False}]
	blocks = []
	for b in system:
		if isinstance(b, str):
			blocks.append({"text": b, "cache": False})
		elif b.get("text"):
			blocks.append({"text": b["text"], "cache": bool(b.get("cache"))})
	return blocks


def _conversation(messages, prompt) -> list:
	if messages:
		return [dict(m) for m in messages]
	if not prompt:
		frappe.throw(_("Nothing to send: give messages or a prompt."))
	return [{"role": "user", "content": prompt}]


def _append(messages: list, item):
	if item is None:
		return
	if isinstance(item, list):
		messages.extend(item)
	else:
		messages.append(item)


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _parse_json(text: str, schema: dict):
	"""(data, None) when the text is JSON matching the schema, else (None, the problem)."""
	import jsonschema

	cleaned = _FENCE.sub("", (text or "").strip())
	try:
		data = json.loads(cleaned)
	except ValueError:
		start, end = cleaned.find("{"), cleaned.rfind("}")
		try:
			data = json.loads(cleaned[start : end + 1]) if start >= 0 and end > start else None
		except ValueError:
			data = None
		if data is None:
			return None, "the reply was not JSON"
	try:
		jsonschema.validate(data, schema)
	except jsonschema.ValidationError as e:
		path = "/".join(str(p) for p in e.absolute_path) or "(root)"
		return None, f"{path}: {e.message}"
	return data, None
