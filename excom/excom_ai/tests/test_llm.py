"""excom's own AI client on Frappe Flow (excom_ai.llm, 2026-12-14): which model a call uses, the fallback on a
retryable failure, tools, the JSON repair turn, cost. A scripted adapter (tests/ai_fixtures) stands in for Flow's model layer,
so nothing touches the network."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from excom.excom_ai import llm
from excom.excom_ai.llm import models
from excom.excom_ai.llm.base import ProviderHTTPError, ToolCall
from excom.excom_ai.tests.ai_fixtures import (
	ScriptedAdapter,
	answer,
	cleanup,
	make_provider,
	make_provider_type,
	settings_for_test,
)

MAIN = "_T LLM Main"
BACKUP = "_T LLM Backup"
SCHEMA = {
	"type": "object",
	"properties": {"intent": {"type": "string"}},
	"required": ["intent"],
	"additionalProperties": False,
}


class TestExcomLLM(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("DocType", "Flow Model"):
			raise cls.skipTest(cls, "Frappe Flow is not on this site")
		make_provider_type()
		make_provider(MAIN, models=[{"model_id": "m-main"}], api_base_url="main")
		make_provider(BACKUP, models=[{"model_id": "m-backup"}], api_base_url="backup")
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		for name in (MAIN, BACKUP):
			if frappe.db.exists("Flow Model", name):
				frappe.delete_doc("Flow Model", name, force=True, ignore_permissions=True)
		cleanup()
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		make_provider_type()
		settings_for_test(default_provider=MAIN)
		ScriptedAdapter.script = {"main": [], "backup": []}
		ScriptedAdapter.seen = []

	def tearDown(self):
		frappe.flags.excom_llm_default_model = None
		frappe.flags.excom_llm_meter = None

	def test_the_default_model_answers_with_its_cost(self):
		ScriptedAdapter.script["main"] = [answer("ok", cost=0.002)]
		r = llm.run(prompt="hello", system="be brief")
		self.assertEqual((r.text, r.model), ("ok", MAIN))
		self.assertAlmostEqual(r.usage.cost, 0.002)
		self.assertAlmostEqual(r.usage.base_cost, 0.002, msg="USD: excom's budgets are in USD")
		request = ScriptedAdapter.seen[0][2]
		self.assertEqual(request.model, "openai/m-main")
		self.assertEqual(request.system, [{"text": "be brief", "cache": False}])

	def test_the_default_comes_from_excom_settings_then_flow(self):
		frappe.flags.excom_llm_default_model = None
		with patch("frappe.db.get_single_value", return_value=BACKUP):
			self.assertEqual(models.default_model(), BACKUP)
		with patch("frappe.db.get_single_value", return_value="no such model"):
			chosen = models.default_model()
		self.assertIn(chosen, models.enabled_models(), "an unknown default falls back to an enabled Flow Model")
		self.assertTrue(llm.ready())

	def test_a_retryable_failure_moves_to_the_next_model(self):
		ScriptedAdapter.script["main"] = [ProviderHTTPError("busy", status_code=429)]
		ScriptedAdapter.script["backup"] = [answer("from backup")]
		with patch.object(models, "enabled_models", return_value=[MAIN, BACKUP]):
			r = llm.run(prompt="hello")
		self.assertEqual((r.text, r.model), ("from backup", BACKUP))

	def test_a_named_model_is_the_only_one_tried(self):
		ScriptedAdapter.script["backup"] = [ProviderHTTPError("busy", status_code=429)]
		with self.assertRaises(llm.AIRequestFailed) as ctx:
			llm.run(prompt="hello", model=BACKUP)
		self.assertEqual(ctx.exception.error_type, "Rate Limit")
		self.assertEqual([s[0] for s in ScriptedAdapter.seen], ["backup"])

	def test_an_auth_failure_is_not_retried(self):
		ScriptedAdapter.script["main"] = [ProviderHTTPError("bad key", status_code=401)]
		ScriptedAdapter.script["backup"] = [answer("never")]
		with patch.object(models, "enabled_models", return_value=[MAIN, BACKUP]):
			with self.assertRaises(llm.AIRequestFailed) as ctx:
				llm.run(prompt="hello")
		self.assertEqual(ctx.exception.error_type, "Auth")
		self.assertEqual(len(ScriptedAdapter.script["backup"]), 1, "the backup was not called")

	def test_json_gets_one_repair_turn(self):
		ScriptedAdapter.script["main"] = [answer("not json"), answer('{"intent": "ooo"}')]
		r = llm.run(prompt="classify", output_schema=SCHEMA)
		self.assertEqual(r.data, {"intent": "ooo"})
		self.assertIn("did not match the required JSON schema", ScriptedAdapter.seen[1][1][-1]["content"])
		ScriptedAdapter.script["main"] = [answer("nope"), answer("still nope")]
		with self.assertRaises(llm.AIRequestFailed):
			llm.run(prompt="classify", output_schema=SCHEMA)

	def test_tools_are_run_and_answered(self):
		seen = []
		tool = {"name": "lookup", "input_schema": {"type": "object", "properties": {"q": {"type": "string"}}},
				"run": lambda args, ctx: seen.append((args, ctx.user)) or {"found": 3}, "tier": "read"}  # fmt: skip
		ScriptedAdapter.script["main"] = [answer(calls=[ToolCall(id="c1", name="lookup", input={"q": "x"})],
												 stop="tool_use"), answer("3 found")]  # fmt: skip
		r = llm.run(prompt="how many", tools=[tool])
		self.assertEqual(r.text, "3 found")
		self.assertEqual(seen, [({"q": "x"}, frappe.session.user)])
		self.assertEqual(r.tool_calls[0]["name"], "lookup")
		self.assertIn('{"found": 3}', str(ScriptedAdapter.seen[1][1][-1]))
		with self.assertRaises(frappe.ValidationError):
			llm.run(prompt="send it", tools=[dict(tool, tier="communicate")])

	def test_the_meter_counts_each_call(self):
		frappe.flags.excom_llm_meter = []
		ScriptedAdapter.script["main"] = [answer("a", cost=0.001), answer("b", cost=0.003)]
		llm.run(prompt="one")
		llm.run(prompt="two")
		self.assertEqual(frappe.flags.excom_llm_meter, [0.001, 0.003])

	def test_no_model_is_a_clear_error(self):
		frappe.flags.excom_llm_default_model = None
		with patch.object(models, "default_model", return_value=None):
			with self.assertRaises(models.RoutingError):
				llm.run(prompt="hello")
