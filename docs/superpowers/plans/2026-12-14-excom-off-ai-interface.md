# Excom off AI Interface (2026-12-14)

Owner: "remove the dependence of AI Interface completely from all other apps" (+ "remove spending caps").
Only excom depends on it (raven's "AI Settings" is Raven's own; accounts_intelligence already on Flow).

Ruling: excom gets its own small AI client on Frappe Flow's models/keys through LiteLLM (sync, JSON answers, tools),
ported from ai_interface chat.run minus routing rules, templates, AI-Interface budgets, privacy policy, AI Call Log.
Rewriting the engine onto async Flow runs would be far bigger. Excom's OWN caps (agent daily/monthly, settings
daily_budget_total) keep working, costed from Excom AI Task.ai_cost (USD, LiteLLM's price).

Steps
- [x] 1. excom/excom_ai/llm/: base.py, litellm_provider.py (copy), models.py (Flow Model target + default model:
      Excom AI Settings.default_model -> Flow Assistant agent's model -> first enabled chat Flow Model), chat.py
      (port of chat.run: system blocks, prompt/messages, output_schema + 1 repair, tools + tiers, effort, max_tokens,
      cache; result text/data/usage{cost, base_cost}/model/provider). Tests: excom_ai/tests/test_llm.py.
- [x] 2. Call sites -> excom llm: engine/runner.py (ai(), _budget_refusal -> own BudgetExceeded + per-agent caps from
      Excom AI Task.ai_cost), responder.py, builder/brief.py, builder/service.py, vision use, setup_guide (_provider,
      test run), excom_ads/connections.py, builder/brief.ai_ready.
- [x] 3. Spend: engine/gates.py + monitor.py sum Excom AI Task.ai_cost, not AI Call Log.
- [x] 4. Evals: remove (evals.py, setup seed, learning/monitor gates, hooks ai_eval_targets).
- [x] 5. Doctypes: Excom AI Task.ai_log (Link AI Call Log) -> remove; Excom AI Agent Type.brief_prompt (Link AI Prompt
      Template) -> remove/replace; descriptions mentioning ai_interface; excom_ai_settings AI App Policy sync removed.
- [x] 6. Tests: excom_ai/tests/ai_fixtures.py replaces ai_interface.tests helpers (make_provider, make_provider_type,
      settings_for_test, ScriptedAdapter, answer); 20 test modules switched.
- [x] 7. Frontend AISetupAdmin.tsx link /app/ai-settings -> /app/flow-provider; build.
- [x] 8. grep excom for ai_interface = 0; excom suites; commit, push.

Done 2026-12-14. excom_ai suites 381 + test_llm 9 green (1 skip: harvey import, opt-in); frontend typecheck, tests, build OK.

Rulings
- Evals kept, not removed: evals.run_set(model, effort) scores CASES through responder.eval_classify on the model under
  trial (no AI Eval Set doctype). The agent model gate (monitor.gate_change) and the cost check (learning.cost_check)
  use it. Cost of a pass is metered through frappe.flags.excom_llm_meter.
- Per-call budget refusal dropped (owner: "remove spending caps"). Excom's own pre-task gates stay (gates.over_budget:
  agent daily/monthly, settings daily_budget_total), costed from Excom AI Task.ai_cost in USD.
- Purchase pack PDFs/images: Frappe Flow's extract_file (text layer, OCR), no vision model call.
- Excom AI Settings.prompt_retention_days removed (it only fed AI Interface's policy; excom stores no prompts).
- default_model / agent model became Links to Flow Model; patch v1_0.ai_models_to_flow maps old ids, clears the rest
  (logged: "Excom: AI models moved to Flow").
- Builder usage figures read Excom AI Task.ai_cost (AI Call Log gone).
- Also off AI Interface: indian_hrms_compliance (compliance_assistant: one LiteLLM call on a Flow Model).
