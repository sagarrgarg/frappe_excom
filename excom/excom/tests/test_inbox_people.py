"""Every lead can be found and opened from the Inbox, whether or not it has a chat (2026-12-20)."""

import frappe
from frappe.tests.utils import FrappeTestCase

from excom.excom.api import record


def _lead(name, phone, **values):
	return frappe.get_doc({"doctype": "Lead", "first_name": name, "mobile_no": phone, "status": "Lead", **values}).insert(ignore_permissions=True)


def _identity_of(lead):
	return frappe.db.get_value("Omni Identity Link", {"linked_doctype": "Lead", "linked_name": lead}, "parent")


class _PeopleCase(FrappeTestCase):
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


class TestInboxPeople(_PeopleCase):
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


class TestOwnerFilter(_PeopleCase):
	"""A manager filters the Inbox by who owns the lead (Lead owner, not who the chat is assigned to)."""

	def _chat(self, lead):
		acc = frappe.get_all("Excom Thread", fields=["channel", "account_doctype", "account"], limit=1)
		if not acc:
			self.skipTest("needs one thread on the site to copy its account")
		t = frappe.get_doc({"doctype": "Excom Thread", "omni_identity": _identity_of(lead.name), "status": "Open",
			"thread_key": f"qa-ppl-{lead.name}", "last_message_at": frappe.utils.now_datetime(), **acc[0]})
		t.flags.ignore_mandatory = True
		return t.insert(ignore_permissions=True).name

	def test_chats_and_leads_by_owner(self):
		from excom.excom.api.chat import get_threads

		mine = _lead("QA Ppl Owned By Admin", "+919811100211")
		theirs = _lead("QA Ppl Owned By Guest", "+919811100212")
		nobody = _lead("QA Ppl Owned By Nobody", "+919811100213")
		quiet = _lead("QA Ppl Admin No Chat", "+919811100214")
		frappe.db.set_value("Lead", mine.name, "lead_owner", "Administrator")
		frappe.db.set_value("Lead", quiet.name, "lead_owner", "Administrator")
		frappe.db.set_value("Lead", theirs.name, "lead_owner", "Guest")
		frappe.db.set_value("Lead", nobody.name, "lead_owner", None)
		chats = {lead.name: self._chat(lead) for lead in (mine, theirs, nobody)}
		names = lambda rows: {r["name"] for r in rows}  # noqa: E731
		admin = names(get_threads(lead_owner="Administrator", limit=500))
		self.assertIn(chats[mine.name], admin)
		self.assertNotIn(chats[theirs.name], admin)
		none = names(get_threads(lead_owner="__none__", limit=500))
		self.assertIn(chats[nobody.name], none)
		self.assertNotIn(chats[mine.name], none)
		# the owner's leads with no chat, for under the list
		leads = {r["lead"]: r for r in record.search_leads(owner="Administrator", limit=50)}
		self.assertIn(quiet.name, leads)
		self.assertFalse(leads[quiet.name]["has_chat"])
		self.assertNotIn(theirs.name, leads)
		owners = {o["user"]: o for o in record.lead_owners()}
		self.assertGreaterEqual(owners["Administrator"]["leads"], 2)
		self.assertTrue(owners["Administrator"]["name"])


class TestLatestUpdate(_PeopleCase):
	"""The Inbox row says the latest note about the person, so nobody needs a separate Leads page for it."""

	def test_the_row_carries_the_latest_note_wherever_it_was_written(self):
		from excom.excom.api.chat import get_threads

		lead = _lead("QA Ppl Noted", "+919811100221")
		acc = frappe.get_all("Excom Thread", fields=["channel", "account_doctype", "account"], limit=1)
		if not acc:
			self.skipTest("needs one thread on the site to copy its account")
		t = frappe.get_doc({"doctype": "Excom Thread", "omni_identity": _identity_of(lead.name), "status": "Open",
			"thread_key": "qa-ppl-noted", "last_message_at": "2026-11-01 09:00:00", **acc[0]})
		t.flags.ignore_mandatory = True
		t.insert(ignore_permissions=True)
		doc = frappe.get_doc("Lead", lead.name)
		doc.append("notes", {"note": "<p>Ringing, call after 5</p>", "added_by": "Administrator", "added_on": "2026-11-02 10:00:00"})
		doc.save(ignore_permissions=True)
		frappe.get_doc({"doctype": "Comment", "comment_type": "Comment", "reference_doctype": "Lead", "reference_name": lead.name,
			"content": "older comment", "comment_email": "Administrator"}).insert(ignore_permissions=True)
		frappe.db.set_value("Comment", {"reference_name": lead.name, "content": "older comment"}, "creation", "2026-11-01 12:00:00")
		row = next(r for r in get_threads(search="QA Ppl Noted", limit=50) if r["name"] == t.name)
		self.assertEqual(row["latest_note"]["text"], "Ringing, call after 5")
		self.assertEqual(row["latest_note"]["by"], frappe.utils.get_fullname("Administrator"))
		self.assertTrue(str(row["latest_note"]["at"]).startswith("2026-11-02 10:00"))
