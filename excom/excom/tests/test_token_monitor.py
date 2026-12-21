"""The daily token check warns only about mailboxes that sign in with an OAuth refresh token (Gmail).

A JMAP mailbox signs in with its own credentials and never has a refresh token, so asking it for one raised
"Missing refresh token — re-authorize" every day for a mailbox that was working (prod, Kiara Export Sales)."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from excom.excom.tasks import token_monitor

DOCTYPE = "Excom Channel Account"


class TestTokenMonitor(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Excom Channel", "email"):
			self.skipTest("email Excom Channel not seeded on this site")

	def account(self, provider):
		doc = frappe.get_doc({"doctype": DOCTYPE, "account_name": f"QA Token {provider} {frappe.generate_hash(length=6)}",
			"channel": "email", "status": "Active", "email_provider": provider,
			"email_address": f"{provider.lower()}@example.com"})
		doc.flags.ignore_mandatory = True
		doc.flags.ignore_validate = True
		doc.insert(ignore_permissions=True)
		frappe.db.set_value(DOCTYPE, doc.name, "email_authorized", 1, update_modified=False)
		self.addCleanup(frappe.delete_doc, DOCTYPE, doc.name, force=True, ignore_permissions=True)
		return doc

	def test_only_a_gmail_mailbox_without_a_refresh_token_is_reported(self):
		gmail, jmap = self.account("Gmail"), self.account("JMAP")
		with patch.object(token_monitor, "_send_expiry_alert") as alert:
			token_monitor._check_email_token_expiry()
		reported = {c.args[0] for c in alert.call_args_list}
		self.assertIn(gmail.account_name, reported)
		self.assertNotIn(jmap.account_name, reported)
