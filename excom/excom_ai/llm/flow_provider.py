"""The one adapter for every model: Frappe Flow's own model layer (flow_harness), the way Flow's chat calls a model.

Frappe 16.68 dropped LiteLLM from Flow; every vendor is reached through Flow's harness (`flow_harness.model.get_model`
for a Flow Model's id, key, base, API and params, then one `Model.run` turn). Frappe 16.65 has the same harness
interface, with LiteLLM underneath, so this adapter runs on both. There is no vendor code here.

A request goes out as a harness `ModelRequest`: the system blocks joined into the system prompt, the messages as
harness transcript messages, client tools in the OpenAI function shape Flow's adapters take, and per-call `params`
(reasoning effort, JSON output). The answer comes back as a ProviderResponse: text, tool calls, tokens, the
assistant turn itself (sent back unchanged in a tool loop) and Flow's cost in USD.

JSON output: a schema always goes in the system prompt (the caller validates the answer and asks once for a repair);
a model on the chat-completions API (or LiteLLM on 16.65) also gets it as `response_format`, an OpenAI Responses
model as `text.format`. Other APIs (Anthropic, Gemini) would refuse those fields, so they get the prompt only.
"""

from __future__ import annotations

import asyncio
import json

from excom.excom_ai.llm.base import (
	BaseProvider,
	CompletionRequest,
	ProviderHTTPError,
	ProviderResponse,
	ToolCall,
)

MEDIA_SIGNATURES = (
	(b"\x89PNG\r\n\x1a\n", "image/png"),
	(b"\xff\xd8", "image/jpeg"),
	(b"GIF8", "image/gif"),
	(b"%PDF", "application/pdf"),
)
# the APIs whose request takes OpenAI's response_format (LiteLLM translates it for every vendor on Frappe 16.65)
RESPONSE_FORMAT_APIS = {"chat_completions", "litellm"}
STOP_REASONS = {"stop": "end_turn", "length": "max_tokens", "tool_use": "tool_use", "aborted": "aborted"}
SCHEMA_INSTRUCTION = "Reply with only a JSON object (no prose, no code fence) that matches this JSON Schema:\n{schema}"


def _strict_ready(schema) -> bool:
	"""Whether a schema meets strict mode (additionalProperties false, every property required, all the way down);
	a vendor refuses a strict request that does not."""
	if not isinstance(schema, dict):
		return False
	if schema.get("type") == "object":
		props = schema.get("properties") or {}
		if schema.get("additionalProperties") is not False or set(schema.get("required") or []) != set(props):
			return False
		return all(
			_strict_ready(p)
			for p in props.values()
			if isinstance(p, dict) and p.get("type") in ("object", "array")
		)
	if schema.get("type") == "array":
		return (
			_strict_ready(schema.get("items") or {})
			if (schema.get("items") or {}).get("type") in ("object", "array")
			else True
		)
	return True


class FlowProvider(BaseProvider):
	FEATURES = frozenset({"system", "json", "tools", "effort"})

	def complete(
		self,
		request: CompletionRequest,
		credential: str = "",
		auth_type: str = "API Key",
		api_base_url: str = "",
		timeout: int = 120,
		api: str | None = None,
		params: dict | None = None,
		attachments: dict | None = None,
	) -> ProviderResponse:
		"""One model turn. `api` and `params` are the Flow Model's (model_config); `attachments` maps the id of an
		attachment in the messages to its bytes."""
		from flow_harness.model import ModelRequest, ProviderError, get_model
		from flow_harness.model.reasoning import reasoning_params

		kwargs = {"api_key": credential or None, "api_base": api_base_url or None, "params": params or None}
		if api:  # Frappe 16.65's get_model takes no api; a Flow Model there never has one
			kwargs["api"] = api
		model = get_model(request.model, **kwargs)

		system = "\n\n".join(b["text"] for b in request.system if b.get("text"))
		call_params: dict = {}
		if request.effort:
			call_params.update(reasoning_params(request.model, request.effort) or {})
		if request.output_schema:
			instruction = SCHEMA_INSTRUCTION.format(schema=json.dumps(request.output_schema, ensure_ascii=False))
			system = f"{system}\n\n{instruction}" if system else instruction
			call_params.update(self._json_params(getattr(model, "api", ""), request.output_schema))

		harness_request = ModelRequest(
			messages=self._transcript(request.messages),
			tools=self._tools(request.tools) or None,
			system_prompt=system or "You are a helpful assistant.",
			stream=False,
			max_output_tokens=request.max_tokens,
			resolve_attachment=attachments.__getitem__ if attachments else None,
			params=call_params or None,
		)
		try:
			turn, usage = asyncio.run(asyncio.wait_for(self._run(model, harness_request), timeout))
		except ProviderError as e:
			raise ProviderHTTPError(f"{e.kind}: {e.detail}", e.status_code, e.detail[:500]) from e
		except TimeoutError as e:
			raise ProviderHTTPError(f"The model did not answer in {timeout} seconds (timed out).", 408) from e
		return self._response(turn, usage, request.model)

	def tool_results_message(self, results: list[dict]) -> list:
		"""One harness ToolResult per call: results [{"id", "name", "content", "is_error"}]."""
		from flow_harness.events import ToolResult

		return [ToolResult(tool_call_id=r["id"], name=r.get("name") or "", content=r["content"],
						   is_error=bool(r.get("is_error"))) for r in results]  # fmt: skip

	def chat(self, messages, model, max_tokens, temperature=0.7, credential="", auth_type="API Key",
			 api_base_url="", timeout=120) -> ProviderResponse:  # fmt: skip
		system = [{"text": m["content"]} for m in messages if m["role"] == "system"]
		rest = [m for m in messages if m["role"] != "system"]
		return self.complete(CompletionRequest(messages=rest, model=model, max_tokens=max_tokens, system=system),
							 credential=credential, api_base_url=api_base_url, timeout=timeout,
							 params={"temperature": temperature})  # fmt: skip

	def vision(self, messages, images, model, max_tokens, credential="", auth_type="API Key", api_base_url="",
			   timeout=120) -> ProviderResponse:  # fmt: skip
		from flow_harness.events import AttachmentContent, TextContent, UserMessage

		system = [{"text": m["content"]} for m in messages if m["role"] == "system"]
		text = "\n\n".join(m["content"] for m in messages if m["role"] == "user")
		attachments, content = {}, []
		for index, data in enumerate(images):
			mime = self._detect_media_type(data)
			attachments[f"image-{index}"] = data
			content.append(AttachmentContent(id=f"image-{index}", name=f"image-{index}", mime_type=mime,
											 size=len(data), kind="file" if mime == "application/pdf" else "image"))  # fmt: skip
		content.append(TextContent(text=text))
		return self.complete(CompletionRequest(messages=[UserMessage(content=content)], model=model,
											   max_tokens=max_tokens, system=system),
							 credential=credential, api_base_url=api_base_url, timeout=timeout,
							 attachments=attachments)  # fmt: skip

	def fetch_models(self, credential: str = "", auth_type: str = "API Key", api_base_url: str = "") -> list[dict]:
		"""Models are Flow Models (added in the desk), never discovered here."""
		return []

	# ------------------------------------------------------------ request

	@staticmethod
	async def _run(model, harness_request):
		"""The turn's final AssistantMessage and its Usage (a turn always ends with both)."""
		from flow_harness.events import AssistantMessage, Usage

		turn, usage = None, None
		async for event in model.run(harness_request):
			if isinstance(event, AssistantMessage):
				turn = event
			elif isinstance(event, Usage):
				usage = event
		if turn is None:
			raise ProviderHTTPError("The model ended its turn without an answer.")
		return turn, usage

	@staticmethod
	def _json_params(api: str, schema: dict) -> dict:
		strict = _strict_ready(schema)
		if api in RESPONSE_FORMAT_APIS:
			return {"response_format": {"type": "json_schema",
										"json_schema": {"name": "output", "schema": schema, "strict": strict}}}  # fmt: skip
		if api == "responses":
			return {"text": {"format": {"type": "json_schema", "name": "output", "schema": schema, "strict": strict}}}
		return {}

	@staticmethod
	def _tools(tools: list) -> list:
		"""Client tools in the OpenAI function shape every Flow adapter takes; vendor server tools have no
		equivalent here and are left out."""
		wire = []
		for t in tools or []:
			if t.get("type"):
				continue
			function = {
				"name": t["name"],
				"description": t.get("description", ""),
				"parameters": t.get("input_schema") or {"type": "object", "properties": {}},
			}
			wire.append({"type": "function", "function": function})
		return wire

	@staticmethod
	def _transcript(messages: list) -> list:
		"""Harness transcript messages. Harness messages (a turn and tool results this adapter gave back) pass as they
		are; plain {"role", "content"} dicts become user or assistant messages."""
		from flow_harness.events import AssistantMessage, TextContent, ToolResult, UserMessage

		out = []
		for m in messages:
			if not isinstance(m, dict):
				out.append(m)
				continue
			role, content = m.get("role"), m.get("content")
			if isinstance(content, list):  # OpenAI content parts: keep the text
				content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
			content = content or ""
			if role == "assistant":
				out.append(AssistantMessage(content=[TextContent(text=content)] if content else []))
			elif role == "tool":
				out.append(ToolResult(tool_call_id=m.get("tool_call_id") or "", name=m.get("name") or "",
									  content=content))  # fmt: skip
			else:
				out.append(UserMessage(content=content))
		return out

	# ------------------------------------------------------------ answer

	@staticmethod
	def _response(turn, usage, requested_model: str) -> ProviderResponse:
		from flow_harness.events import TextContent
		from flow_harness.events import ToolCall as HarnessToolCall

		if turn.stop_reason == "error":
			raise ProviderHTTPError(turn.error_message or "The model returned an error.")
		text = "".join(b.text for b in turn.content if isinstance(b, TextContent))
		calls = [ToolCall(id=b.id, name=b.name, input=b.arguments or {})
				 for b in turn.content if isinstance(b, HarnessToolCall)]  # fmt: skip
		cache_read = (usage.cache_read_tokens if usage else 0) or 0
		cache_write = (usage.cache_write_tokens if usage else 0) or 0
		return ProviderResponse(
			content=text,
			# Flow's input holds the cached tokens too; excom counts them once, at the cache rate
			input_tokens=max(0, ((usage.input_tokens if usage else 0) or 0) - cache_read - cache_write),
			output_tokens=(usage.output_tokens if usage else 0) or 0,
			model=turn.response_model or requested_model,
			raw_response={"cost_usd": usage.cost if usage else None, "response_id": turn.response_id},
			stop_reason=STOP_REASONS.get(turn.stop_reason, turn.stop_reason),
			tool_calls=calls,
			cache_read_tokens=cache_read,
			cache_write_tokens=cache_write,
			assistant_message=turn,
		)

	@staticmethod
	def _detect_media_type(data: bytes) -> str:
		for signature, media_type in MEDIA_SIGNATURES:
			if data[: len(signature)] == signature:
				return media_type
		if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
			return "image/webp"
		return "image/jpeg"
