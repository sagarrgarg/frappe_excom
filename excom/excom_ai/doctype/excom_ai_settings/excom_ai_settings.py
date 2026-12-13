"""Excom AI: master switch and global rules for AI agents (HLD-007 §5.1).

Off by default. While off, no scheduled work, no AI call and no queue entry happens for any agent.
"""

import frappe
from frappe import _
from frappe.model.document import Document

from excom.excom_ai.doctype.excom_ai_company.excom_ai_company import normalise_domain


class ExcomAISettings(Document):
	def validate(self):
		seen = set()
		for row in self.dnc_domains:
			row.domain = normalise_domain(row.domain)
			if row.domain in seen:
				frappe.throw(_("{0} is listed twice.").format(row.domain))
			seen.add(row.domain)
		from excom.excom_ai.voice import validate_settings

		validate_settings(self)  # the voice service's key length and the longest call
		if self.has_value_changed("effort_classify") and self.get_doc_before_save():
			from excom.excom_ai.monitor import gate_change

			gate_change(effort=self.effort_classify)  # replies are classified at this effort


def is_enabled() -> bool:
	return bool(frappe.db.get_single_value("Excom AI Settings", "enabled"))
