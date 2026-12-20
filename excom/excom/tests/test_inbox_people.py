"""Every lead can be found and opened from the Inbox, whether or not it has a chat (2026-12-20)."""

import frappe
from frappe.tests.utils import FrappeTestCase

from excom.excom.api import record


def _lead(name, phone, **values):
	return frappe.get_doc({"doctype": "Lead", "first_name": name, "mobile_no": phone, "status": "Lead", **values}).insert(ignore_permissions=True)


def _identity_of(lead):
	return frappe.db.get_value("Omni Identity Link", {"linked_doctype": "Lead", "linked_name": lead}, "parent")


class TestInboxPeople(FrappeTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")
		leads = frappe.get_all("Lead", {"first_name": ["like", "QA Ppl %"]}, pluck="name")
		for oi in {_identity_of(lead) for lead in leads} - {None}:
			for t in frappe.get_all("Excom Thread", {"omni_identity": oi}, pluck="name"):
				frappe.delete_doc("Excom Thread", t, force=True, ignore_permissions=True)
			frappe.db.delete("Omni Identity Link", {"parent": oi})
			frappe.db.delete("Omni Identity Channel", {"parent": oi})
			frappe.delete_doc("Omni Identity", oi, force=True, ignore_permissions=True)
		for lead in leads:
			frappe.delete_doc("Lead", lead, force=True, ignore_permissions=True)
		frappe.db.commit()

	def test_a_lead_with_no_chat_is_found_by_name_or_number(self):
		quiet = _lead("QA Ppl Ramesh Traders", "+919811100201", company_name="QA Ppl Ramesh Traders Pvt")
		found = record.search_leads("Ramesh Trad")
		row = next(r for r in found if r["lead"] == quiet.name)
		self.assertFalse(row["has_chat"])
		self.assertEqual(row["status"], "Lead")
		self.assertIn("lead_owner", row)
		self.assertIn(quiet.name, [r["lead"] for r in record.search_leads("98111 00201")])  # spaces in a typed number
		self.assertEqual(record.search_leads("q"), [])  # one letter finds nothing, not everyone

	def test_a_lead_that_has_a_chat_says_so(self):
		lead = _lead("QA Ppl Chatty", "+919811100202")
		oi = _identity_of(lead.name)
		acc = frappe.get_all("Excom Thread", fields=["channel", "account_doctype", "account"], limit=1)
		if not acc:
			self.skipTest("needs one thread on the site to copy its account")
		t = frappe.get_doc({"doctype": "Excom Thread", "omni_identity": oi, "status": "Open", "thread_key": "qa-ppl-1", **acc[0]})
		t.flags.ignore_mandatory = True
		t.insert(ignore_permissions=True)
		row = next(r for r in record.search_leads("QA Ppl Chatty") if r["lead"] == lead.name)
		self.assertTrue(row["has_chat"])
		self.assertEqual(row["omni_identity"], oi)

	def test_an_old_lead_without_a_contact_record_gets_one_when_opened(self):
		lead = _lead("QA Ppl Old Lead", "+919811100203")
		oi = _identity_of(lead.name)
		frappe.db.delete("Omni Identity Link", {"parent": oi})
		frappe.delete_doc("Omni Identity", oi, force=True, ignore_permissions=True)
		frappe.db.set_value("Lead", lead.name, "omni_identity", None)
		self.assertIsNone(_identity_of(lead.name))
		opened = record.open_lead(lead.name)
		self.assertTrue(opened)
		self.assertEqual(_identity_of(lead.name), opened)
		self.assertEqual(record.open_lead(lead.name), opened)  # the same one next time
