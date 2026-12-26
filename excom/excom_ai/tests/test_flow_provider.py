"""excom's model adapter on Frappe Flow's own model layer (flow_harness), not LiteLLM.

Frappe 16.68 removed LiteLLM; Flow calls every vendor through its harness (`flow_harness.model.get_model`). These
tests stand a fake harness model in place of the network and check what the adapter sends and how it reads the
answer: text, tokens, cost, tool calls and tool results, JSON output, effort, errors and timeouts. They also check
that picking a model and its capabilities never import LiteLLM.
"""

import asyncio
import sys
from unittest.mock import patch

import frappe
from flow_harness.events import AssistantMessage, TextContent, ToolResult, Usage, UserMessage
from flow_harness.events import ToolCall as HarnessToolCall
from flow_harness.model import ProviderError
from frappe.tests.utils import FrappeTestCase

from excom.excom_ai.llm import chat, models
from excom.excom_ai.llm.base import CompletionRequest, ProviderHTTPError, ToolCall
from excom.excom_ai.llm.flow_provider import FlowProvider
from excom.excom_ai.tests.ai_fixtures import cleanup, make_provider

MODEL = "_T Flow Adapter"
SCHEMA = {
	"type": "object",
	"properties": {"intent": {"type": "string"}},
	"required": ["intent"],
	"additionalProperties": False,
}


class FakeModel:
	"""A harness model: yields the scripted events (or raises the scripted error) and keeps each request."""

	def __init__(self, events, api="chat_completions", delay=0):
		self.events = events
		self.api = api
		self.delay = delay
		self.requests = []

	async def run(self, request):
		self.requests.append(request)
		if self.delay:
			await asyncio.sleep(self.delay)
		for event in self.events:
			if isinstance(event, Exception):
				raise event
			yield event


def text_answer(text="hello", stop="stop", cost=0.0123):
	return [
		AssistantMessage(content=[TextContent(text=text)], stop_reason=stop),
		Usage(input_tokens=1200, output_tokens=50, cache_read_tokens=200, cost=cost),
	]


def request(**kw):
	kw.setdefault("messages", [{"role": "user", "content": "Classify this reply."}])
	kw.setdefault("model", "openai/gpt-x")
	kw.setdefault("max_tokens", 500)
	return CompletionRequest(**kw)


class TestFlowProvider(FrappeTestCase):
	def call(self, fake, req=None, **kw):
		with patch("flow_harness.model.get_model", return_value=fake) as get_model:
			response = FlowProvider().complete(req or request(), credential="sk-key", api_base_url="https://b.test",
											   **kw)  # fmt: skip
		return response, get_model

	def test_text_answer_with_tokens_and_cost(self):
		fake = FakeModel(text_answer())
		response, get_model = self.call(fake)
		self.assertEqual(response.content, "hello")
		self.assertEqual(response.stop_reason, "end_turn")
		# Flow counts cached tokens inside the input; excom counts them once, at the cache rate
		self.assertEqual((response.input_tokens, response.cache_read_tokens, response.output_tokens), (1000, 200, 50))
		self.assertEqual(response.raw_response["cost_usd"], 0.0123)
		self.assertEqual(get_model.call_args.args[0], "openai/gpt-x")
		self.assertEqual(get_model.call_args.kwargs["api_key"], "sk-key")
		self.assertEqual(get_model.call_args.kwargs["api_base"], "https://b.test")
		# Frappe 16.65's get_model takes no `api`: it is only passed when the Flow Model has one
		self.assertNotIn("api", get_model.call_args.kwargs)

	def test_request_carries_system_messages_and_limit(self):
		fake = FakeModel(text_answer())
		self.call(fake, request(system=[{"text": "You are a buyer's assistant.", "cache": True},
										{"text": "Be brief.", "cache": False}]))  # fmt: skip
		sent = fake.requests[0]
		self.assertEqual(sent.system_prompt, "You are a buyer's assistant.\n\nBe brief.")
		self.assertEqual(sent.max_output_tokens, 500)
		self.assertEqual(len(sent.messages), 1)
		self.assertIsInstance(sent.messages[0], UserMessage)
		self.assertEqual(sent.messages[0].content, "Classify this reply.")

	def test_flow_model_api_and_params_are_passed(self):
		fake = FakeModel(text_answer())
		_, get_model = self.call(fake, api="anthropic_messages", params={"temperature": 0.2})
		self.assertEqual(get_model.call_args.kwargs["api"], "anthropic_messages")
		self.assertEqual(get_model.call_args.kwargs["params"], {"temperature": 0.2})

	def test_tool_call_and_tool_results_round_trip(self):
		turn = AssistantMessage(content=[HarnessToolCall(id="c1", name="lookup", arguments={"q": "PO-1"})],
								stop_reason="tool_use")  # fmt: skip
		fake = FakeModel([turn, Usage(input_tokens=10, output_tokens=5)])
		tools = [{"name": "lookup", "description": "Find a PO", "input_schema": {"type": "object", "properties": {}}}]
		response, _ = self.call(fake, request(tools=tools))
		self.assertEqual(response.stop_reason, "tool_use")
		self.assertEqual(response.tool_calls, [ToolCall(id="c1", name="lookup", input={"q": "PO-1"})])
		self.assertIs(response.assistant_message, turn)
		self.assertEqual(fake.requests[0].tools, [{"type": "function", "function": {
			"name": "lookup", "description": "Find a PO", "parameters": {"type": "object", "properties": {}}}}])

		results = FlowProvider().tool_results_message([{"id": "c1", "name": "lookup", "content": "found",
														"is_error": False}])  # fmt: skip
		self.assertEqual(len(results), 1)
		self.assertIsInstance(results[0], ToolResult)
		self.assertEqual((results[0].tool_call_id, results[0].name, results[0].content), ("c1", "lookup", "found"))

		# the turn and its results go back as they are
		follow = FakeModel(text_answer("done"))
		self.call(follow, request(messages=[{"role": "user", "content": "Find PO-1"}, turn, *results]))
		sent = follow.requests[0].messages
		self.assertIs(sent[1], turn)
		self.assertIs(sent[2], results[0])

	def test_plain_assistant_dicts_are_converted(self):
		fake = FakeModel(text_answer())
		self.call(fake, request(messages=[{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
										  {"role": "user", "content": "c"}]))  # fmt: skip
		sent = fake.requests[0].messages
		self.assertIsInstance(sent[1], AssistantMessage)
		self.assertEqual(sent[1].content[0].text, "b")
		self.assertIsInstance(sent[2], UserMessage)

	def test_json_schema_on_a_chat_completions_model(self):
		fake = FakeModel(text_answer('{"intent": "buy"}'), api="chat_completions")
		self.call(fake, request(output_schema=SCHEMA))
		sent = fake.requests[0]
		self.assertEqual(sent.params["response_format"]["type"], "json_schema")
		self.assertEqual(sent.params["response_format"]["json_schema"]["schema"], SCHEMA)
		self.assertTrue(sent.params["response_format"]["json_schema"]["strict"])
		self.assertIn('"intent"', sent.system_prompt)

	def test_json_schema_on_an_anthropic_model_is_asked_in_the_prompt_only(self):
		fake = FakeModel(text_answer('{"intent": "buy"}'), api="anthropic_messages")
		self.call(fake, request(output_schema=SCHEMA))
		sent = fake.requests[0]
		self.assertNotIn("response_format", sent.params or {})
		self.assertIn('"intent"', sent.system_prompt)

	def test_effort_becomes_flow_reasoning_params(self):
		fake = FakeModel(text_answer())
		self.call(fake, request(effort="high"))
		self.assertEqual(fake.requests[0].params.get("reasoning_effort"), "high")

	def test_provider_error_keeps_its_status(self):
		fake = FakeModel([ProviderError(kind="rate_limit", retryable=True, status_code=429, provider="openai",
										detail="slow down")])  # fmt: skip
		with self.assertRaises(ProviderHTTPError) as caught:
			self.call(fake)
		self.assertEqual(caught.exception.status_code, 429)
		self.assertEqual(chat._classify(caught.exception), "Rate Limit")

	def test_an_error_turn_is_a_failure(self):
		fake = FakeModel([AssistantMessage(stop_reason="error", error_message="bad key"), Usage()])
		with self.assertRaises(ProviderHTTPError) as caught:
			self.call(fake)
		self.assertIn("bad key", str(caught.exception))

	def test_a_slow_model_times_out(self):
		fake = FakeModel(text_answer(), delay=2)
		with self.assertRaises(ProviderHTTPError) as caught:
			self.call(fake, timeout=0.2)
		self.assertEqual(chat._classify(caught.exception), "Timeout")

	def test_cut_off_answer_reports_max_tokens(self):
		fake = FakeModel(text_answer("partial", stop="length"))
		response, _ = self.call(fake)
		self.assertEqual(response.stop_reason, "max_tokens")


class TestModelsWithoutLiteLLM(FrappeTestCase):
	"""Frappe 16.68 has no LiteLLM: picking a model and checking it must not need it."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("DocType", "Flow Model"):
			raise cls.skipTest(cls, "Frappe Flow is not on this site")
		make_provider(MODEL, models=[{"model_id": "openai/gpt-4o-mini"}], api_base_url="main")

	@classmethod
	def tearDownClass(cls):
		if frappe.db.exists("Flow Model", MODEL):
			frappe.delete_doc("Flow Model", MODEL, force=True, ignore_permissions=True)
		cleanup()
		super().tearDownClass()

	def test_target_and_capability_need_no_litellm(self):
		with patch.dict(sys.modules, {"litellm": None}):
			target = models.target(MODEL)
			self.assertEqual(target.model_id, "openai/gpt-4o-mini")
			self.assertEqual(target.api_base_url, "https://main.test")
			self.assertTrue(models.capable(target, {"tools": True}))

	def test_capability_reads_flows_catalog(self):
		target = models.target(MODEL)
		with patch("flow_harness.model.catalog.model_supports_images", return_value=False):
			self.assertFalse(models.capable(target, {"vision": True}))
		with patch("flow_harness.model.catalog.model_limits", return_value=(8000, 4000)):
			self.assertFalse(models.capable(target, {"min_context": 100000}))
			self.assertTrue(models.capable(target, {"min_context": 4000}))

	def test_the_default_adapter_is_flows(self):
		frappe.flags.excom_llm_adapter = None
		self.assertIsInstance(chat.adapter(), FlowProvider)

	def test_no_module_of_the_client_imports_litellm(self):
		import pathlib

		folder = pathlib.Path(models.__file__).parent
		for path in folder.glob("*.py"):
			self.assertNotIn("import litellm", path.read_text(), path.name)
