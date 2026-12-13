"""Excom's AI on Frappe Flow (2026-12-14): Excom AI Settings' default model and each agent's model become Flow Model
names (the fields are Links to Flow Model now). A value that names a Flow Model stays; one that matches a Flow
Model's model id (exactly, or as its last part: "gpt-4o-mini" for "openai/gpt-4o-mini") is set to that Flow Model;
anything else is cleared, so the agent uses the default. What changed is in the log ("Excom: AI models moved to
Flow"). Runs before the schema sync, while the columns are still plain text.
"""

import frappe


def _flow_model(value: str) -> str | None:
	if not value:
		return None
	if frappe.db.exists("Flow Model", value):
		return value
	return frappe.db.get_value("Flow Model", {"model_id": value}, "name") or frappe.db.get_value(
		"Flow Model", {"model_id": ["like", f"%/{value}"]}, "name"
	)


def execute():
	if not frappe.db.table_exists("Flow Model"):
		return
	changes = []
	old = frappe.db.get_single_value("Excom AI Settings", "default_model")
	new = _flow_model(old)
	if old and old != new:
		frappe.db.sql("UPDATE `tabSingles` SET value = %s WHERE doctype = 'Excom AI Settings' AND field = 'default_model'",
					  new or "")  # fmt: skip
		changes.append(f"Excom AI Settings default model: {old} -> {new or 'blank'}")
	if frappe.db.table_exists("Excom AI Agent"):
		for name, value in frappe.db.sql("SELECT name, model FROM `tabExcom AI Agent` WHERE IFNULL(model, '') != ''"):
			new = _flow_model(value)
			if new != value:
				frappe.db.sql("UPDATE `tabExcom AI Agent` SET model = %s WHERE name = %s", (new, name))
				changes.append(f"{name}: {value} -> {new or 'blank'}")
	if changes:
		frappe.log_error(title="Excom: AI models moved to Flow", message="\n".join(changes))
