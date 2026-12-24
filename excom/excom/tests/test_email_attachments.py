"""Files sent with an email from Excom (channels/email/attachments.py, outbound, the Gmail provider, drafts and
scheduled sends). The JMAP side is in test_jmap_provider. Mail servers are mocked: nothing leaves the machine.

Before this, the paperclip on an email conversation uploaded the file and then failed with "Use the email API ...
for email threads": the email API had no way to carry a file."""

import base64
import email
import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from excom.excom.api import email as api
from excom.excom.channels.email import attachments, drafts, outbound
from excom.excom.channels.email.providers import gmail
from excom.excom.tests.fixtures import purge_users
from excom.excom.tests.test_core_flows import _cleanup, _mk_identity

DOC = b"qa quote: 500 water guns, FOB Nhava Sheva"


class FakeProvider:
	def __init__(self):
		self.sent = []

	def send(self, account, mail):
		self.sent.append(mail)
		return {"id": f"qa-{len(self.sent)}", "thread_id": "qa-t", "message_id_header": "<qa@x>"}

	def save_draft(self, account, mail, draft_id=""):
		self.sent.append(mail)
		return {"draft_id": "qa-d", "id": "qa-d", "thread_id": "qa-t"}


class TestEmailAttachments(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		_cleanup()
		self.addCleanup(_cleanup)
		self.file = frappe.get_doc({"doctype": "File", "file_name": "qa-quote.txt", "content": DOC, "is_private": 1}).insert(
			ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "File", self.file.name, force=True, ignore_permissions=True)
		self.url = self.file.file_url

	def _thread(self):
		oi = _mk_identity("QA Attach Person", "+919900000811")
		frappe.db.set_value("Omni Identity", oi.name, "primary_email", "qa.attach@example.com")
		acc = frappe.get_all("Excom Channel Account", filters={"channel": "email"}, pluck="name", limit=1)
		acc = acc[0] if acc else frappe.get_doc({"doctype": "Excom Channel Account", "account_name": "QA Attach Acc",
			"channel": "email", "status": "Active", "email_address": "qa@example.com"}).insert(ignore_permissions=True).name
		return frappe.get_doc({"doctype": "Excom Thread", "omni_identity": oi.name, "channel": "email",
			"account_doctype": "Excom Channel Account", "account": acc, "thread_key": "qa-attach-1", "status": "Open",
			"last_message_at": now_datetime()}).insert(ignore_permissions=True)

	# ── reading the files ──

	def test_files_are_read_from_their_urls_once_each(self):
		files = attachments.load(json.dumps([self.url, {"url": self.url, "name": "qa-quote.txt"}]))
		self.assertEqual(len(files), 1, "the same file twice is attached once")
		f = files[0]
		self.assertEqual((f["filename"], f["mime_type"], f["content"], f["size"]), ("qa-quote.txt", "text/plain", DOC, len(DOC)))
		self.assertEqual(attachments.load(""), [])

	def test_a_missing_or_forbidden_file_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			attachments.load([self.url + "-gone"])
		with patch.object(attachments.frappe, "has_permission", return_value=False), self.assertRaises(frappe.PermissionError):
			attachments.load([self.url])

	def test_a_salesperson_sends_their_own_file_never_someone_elses(self):
		"""Real permissions, no mocks: a private file is the uploader's, so a URL typed into the request cannot
		mail out another person's document."""
		users = ("qa.attach.one@example.com", "qa.attach.two@example.com")
		self.addCleanup(purge_users, *users)
		for u in users:
			if not frappe.db.exists("User", u):
				frappe.get_doc({"doctype": "User", "email": u, "first_name": u.split("@")[0], "send_welcome_email": 0,
					"roles": [{"role": "Excom Agent"}]}).insert(ignore_permissions=True)
		frappe.set_user(users[0])
		mine = frappe.get_doc({"doctype": "File", "file_name": "qa-mine.txt", "content": b"mine", "is_private": 1}).insert()
		self.addCleanup(frappe.delete_doc, "File", mine.name, force=True, ignore_permissions=True)
		self.assertEqual(attachments.load([mine.file_url])[0]["content"], b"mine")
		frappe.set_user(users[1])
		with self.assertRaises(frappe.PermissionError):
			attachments.load([mine.file_url])
		frappe.set_user("Administrator")

	def test_too_much_is_refused_with_the_limit(self):
		with patch.object(attachments, "MAX_TOTAL", 10), self.assertRaises(frappe.ValidationError) as ctx:
			attachments.load([self.url])
		self.assertIn("MB", str(ctx.exception))

	# ── Gmail ──

	def _mail(self, **kw):
		return {"to": "qa.attach@example.com", "cc": "", "bcc": "", "subject": "Quote", "body_html": "<p>Quote attached</p>",
			"in_reply_to": "", "references": "", "thread_id": "", "from_name": "", "draft_id": "",
			"attachments": attachments.load([self.url]), **kw}

	def test_the_gmail_message_carries_the_file(self):
		acc = frappe._dict(name="G", email_address="qa@example.com")
		msg = email.message_from_bytes(base64.urlsafe_b64decode(gmail._raw(acc, self._mail())))
		self.assertEqual(msg.get_content_type(), "multipart/mixed")
		parts = msg.get_payload()
		self.assertEqual(parts[0].get_content_type(), "multipart/alternative", "the text and HTML stay together")
		self.assertEqual((parts[1].get_content_type(), parts[1].get_filename()), ("text/plain", "qa-quote.txt"))
		self.assertEqual(parts[1].get_payload(decode=True), DOC)
		plain = email.message_from_bytes(base64.urlsafe_b64decode(gmail._raw(acc, self._mail(attachments=[]))))
		self.assertEqual(plain.get_content_type(), "multipart/alternative", "without files the message is as before")

	def test_gmail_sends_files_through_its_upload_address(self):
		calls = []

		class Resp:
			status_code, content = 200, b"{}"

			def raise_for_status(self):
				pass

			def json(self):
				return {"id": "g1", "threadId": "t9", "labelIds": ["SENT"]}

		def fake(method, url, **kw):
			calls.append((method, url, kw))
			return Resp()

		acc = frappe._dict(name="G", email_address="qa@example.com")
		with patch.object(gmail.requests, "request", fake), patch.object(gmail.gs, "_headers", lambda name: {"Authorization": "Bearer qa"}), \
				patch.object(gmail, "get_meta", lambda account, mid: {}):
			out = gmail.send(acc, self._mail(thread_id="t9"))
		method, url, kw = calls[0]
		self.assertEqual((method, url), ("POST", "https://gmail.googleapis.com/upload/gmail/v1/users/me/messages/send"))
		self.assertEqual(kw["params"], {"uploadType": "multipart"})
		self.assertIn(b'"threadId": "t9"', kw["data"])
		self.assertIn(b"qa-quote.txt", kw["data"])
		self.assertTrue(kw["headers"]["Content-Type"].startswith("multipart/related; boundary="))
		self.assertEqual((out["id"], out["thread_id"]), ("g1", "t9"))

	# ── sending from a conversation ──

	def test_a_reply_with_files_sends_them_and_drops_the_mailbox_draft(self):
		t = self._thread()
		draft = frappe.get_doc({"doctype": "Excom Email Draft", "thread": t.name, "account": t.account, "author": "Administrator",
			"origin": "Excom", "to_addr": "qa.attach@example.com", "subject": "Quote", "body_html": "<p>Quote attached</p>"}).insert(
			ignore_permissions=True)
		fake = FakeProvider()
		with patch.object(outbound.P, "get", lambda account: fake), \
				patch.object(drafts, "handle_for_send", side_effect=AssertionError("a draft without its files must not be sent")):
			name = outbound.send_email_reply(t.name, "qa.attach@example.com", "Quote", "<p>Quote attached</p>",
				draft_name=draft.name, attachments=[self.url])
		mail = fake.sent[0]
		self.assertEqual(mail["draft_id"], "", "a fresh email goes, with the files")
		self.assertEqual([(f["filename"], f["content"]) for f in mail["attachments"]], [("qa-quote.txt", DOC)])
		self.assertFalse(frappe.db.exists("Excom Email Draft", draft.name))
		listed = json.loads(frappe.db.get_value("Excom Message", name, "content_json"))["attachments"]
		self.assertEqual(listed, [{"filename": "qa-quote.txt", "file_url": self.url, "size": len(DOC)}])

	def test_the_api_passes_the_files_on(self):
		t = self._thread()
		got = []
		with patch.object(api, "send_email_reply", lambda **kw: got.append(kw) or "MSG-OK"):
			api.send_email(t.name, "qa.attach@example.com", "Quote", "<p>x</p>", attachments=json.dumps([self.url]))
		self.assertEqual(got[0]["attachments"], [self.url])

	def test_a_scheduled_email_keeps_its_files(self):
		t = self._thread()
		got = []
		with patch.object(api, "send_email_reply", lambda **kw: got.append(kw) or "MSG-OK"):
			r = api.send_email(t.name, "qa.attach@example.com", "Quote", "<p>x</p>", send_at=str(add_to_date(now_datetime(), minutes=30)),
				attachments=json.dumps([self.url]))
			self.assertEqual(json.loads(frappe.db.get_value("Excom Message", r["message_name"], "content_json"))["attachments"], [self.url])
			frappe.db.set_value("Excom Message", r["message_name"], "scheduled_at", add_to_date(now_datetime(), minutes=-1))
			api.send_scheduled_emails()
		self.assertEqual(got[0]["attachments"], [self.url])

	def test_a_draft_remembers_its_files(self):
		t = self._thread()
		fake = FakeProvider()
		files = [{"url": self.url, "name": "qa-quote.txt"}]
		with patch.object(drafts.P, "get", lambda account: fake):
			out = drafts.save(t.name, "qa.attach@example.com", subject="Quote", body_html="<p>x</p>", attachments=json.dumps(files))
		self.assertEqual(out["attachments"], files)
		self.assertNotIn("attachments", fake.sent[0], "typing does not upload the files to the mailbox again and again")
		self.assertEqual(drafts.for_thread(t.name)["attachments"], files)
