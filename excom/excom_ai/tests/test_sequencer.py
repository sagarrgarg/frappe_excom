"""Excom AI Phase 1E: sequencer and sender (HLD-007 §11.1, Appendix A). Windows in the buyer's
time zone, follow-up order and waits, caps, the company stop, paced sending, and the dry run.
Sending itself is stubbed at Excom's mail send, so nothing leaves."""

from datetime import datetime
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime, nowdate

from excom.excom.tests.fixtures import purge_users
from excom.excom_ai import mail, sequencer
from excom.excom_ai.engine import inbound, ownership, proposals, registry, tasks

OWNER = "qa.seq.owner@example.com"
BACKUP = "qa.seq.backup@example.com"
TEAM = "QA Sequencer Desk"
BOX = "QA Sequencer Box"


def _cleanup():
	frappe.set_user("Administrator")
	agents = frappe.get_all("Excom AI Agent", {"agent_name": ["like", "QA Seq%"]}, pluck="name")
	for dt in ("Excom AI Proposal", "Excom AI Task", "Excom AI Enrollment", "Excom AI Sequence"):
		frappe.db.delete(dt, {"agent": ["in", agents or ["-"]]})
	comps = frappe.get_all("Excom AI Company", {"company_name": ["like", "QA Seq%"]}, pluck="name")
	frappe.db.delete("Excom AI Person", {"company": ["in", comps or ["-"]]})
	for c in comps:
		p = frappe.db.get_value("Excom AI Company", c, "prospect")
		frappe.db.delete("Excom AI Company", {"name": c})
		if p:
			for a in frappe.get_all("Dynamic Link", {"link_doctype": "Prospect", "link_name": p, "parenttype": "Address"}, pluck="parent"):
				frappe.delete_doc("Address", a, force=True, ignore_permissions=True)
			frappe.delete_doc("Prospect", p, force=True, ignore_permissions=True)
	for lead in frappe.get_all("Lead", {"email_id": ["like", "%qa-seq.example"]}, pluck="name"):
		from excom.excom_ai.tests.test_ai_records import _delete_lead

		_delete_lead(lead)
	accs = frappe.get_all("Excom Channel Account", {"account_name": BOX}, pluck="name")
	for t in frappe.get_all("Excom Thread", {"account": ["in", accs or ["-"]]}, pluck="name"):
		frappe.db.delete("Excom Message", {"thread": t})
		frappe.delete_doc("Excom Thread", t, force=True, ignore_permissions=True)
	for name in agents:
		user = frappe.db.get_value("Excom AI Agent", name, "service_user")
		frappe.delete_doc("Excom AI Agent", name, force=True, ignore_permissions=True)
		if user and frappe.db.exists("User", user):
			frappe.db.delete("Excom Team Member", {"user": user})
			frappe.delete_doc("User", user, force=True, ignore_permissions=True)
	for a in accs:
		frappe.delete_doc("Excom Channel Account", a, force=True, ignore_permissions=True)
	if frappe.db.exists("Excom Team", TEAM):
		frappe.delete_doc("Excom Team", TEAM, force=True, ignore_permissions=True)
	purge_users(OWNER, BACKUP)
	frappe.db.commit()


class TestSequencer(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.flags.mute_emails = True
		_cleanup()
		for email in (OWNER, BACKUP):
			u = frappe.get_doc({"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0})
			u.insert(ignore_permissions=True)
			u.add_roles("Excom Agent")
		frappe.get_doc({"doctype": "Excom Team", "team_name": TEAM, "members": [
			{"user": OWNER, "role": "Manager"}, {"user": BACKUP, "role": "Member"}]}).insert(ignore_permissions=True)
		cls.box = frappe.get_doc({"doctype": "Excom Channel Account", "account_name": BOX, "channel": "email", "status": "Active",
			"email_address": "export@qa-seq-ours.example"}).insert(ignore_permissions=True)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		_cleanup()
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Excom AI Settings", "enabled", 1)
		self.addCleanup(frappe.db.set_single_value, "Excom AI Settings", "enabled", 0)
		type(self).n = getattr(type(self), "n", 0) + 1

	def agent(self, status="Live", warm_days=30, cap=40):
		a = frappe.get_doc({"doctype": "Excom AI Agent", "agent_name": f"QA Seq {self.n}", "agent_type": "Sales",
			"owner_user": OWNER, "backup_user": BACKUP, "team": TEAM,
			"markets": [{"country": "Mexico", "language": "es", "timezone": "America/Mexico_City"}],
			"channels": [{"channel_account": self.box.name, "purpose": "Outreach and replies", "daily_cap": cap,
				"warmup_start": add_days(nowdate(), -warm_days)}]}).insert(ignore_permissions=True)
		a.db_set({"status": status, "brief_approved_on": now_datetime(), "readiness_state": "Ready"})
		ownership.evaluate(frappe.get_doc("Excom AI Agent", a.name))
		frappe.db.commit()
		return frappe.get_doc("Excom AI Agent", a.name)

	def ready_people(self, agent, n=2, per_company=1):
		out = []
		type(self).batch = getattr(type(self), "batch", 0) + 1
		for k in range(n):
			i = f"{self.batch}-{k}"
			c = frappe.get_doc({"doctype": "Excom AI Company", "company_name": f"QA Seq Co {self.n}-{i}",
				"domain": f"co{self.n}-{i}.qa-seq.example", "country": "Mexico", "agent": agent.name, "status": "Contacts found",
				"fit_score": 90 - k}).insert(ignore_permissions=True)
			for j in range(per_company):
				out.append(frappe.get_doc({"doctype": "Excom AI Person", "company": c.name, "email": f"p{j}@{c.domain}",
					"is_inbox": 1, "email_status": "Verified", "status": "Ready", "language": "es"}).insert(ignore_permissions=True))
		frappe.db.commit()
		return out

	# ---- windows

	def test_windows_in_the_buyers_time(self):
		zone = "America/Mexico_City"
		with patch.object(sequencer, "get_system_timezone", return_value="Asia/Kolkata"):
			# Monday 2026-11-09 20:30 in India is 09:00 in Mexico City: inside the window
			self.assertTrue(sequencer.in_window(datetime(2026, 11, 9, 20, 30), zone))
			# Monday 10:00 in India is Sunday 22:30 in Mexico: the next window is Monday 08:00 there (19:30 India)
			nxt = sequencer.next_window(datetime(2026, 11, 9, 10, 0), zone, spread=False)
			self.assertEqual(nxt, datetime(2026, 11, 9, 19, 30))
			# Friday after hours -> Monday 08:00 there
			nxt = sequencer.next_window(datetime(2026, 11, 14, 6, 0), zone, spread=False)
			self.assertEqual((nxt.weekday(), nxt.hour, nxt.minute), (0, 19, 30))
			self.assertEqual(sequencer.add_business_days(datetime(2026, 11, 13, 20, 30), 3, zone).weekday(), 2, "Fri + 3 = Wed")

	# ---- enrolling

	def test_shadow_enrols_without_touching_the_crm_live_promotes(self):
		shadow = self.agent(status="Shadow")
		self.ready_people(shadow, n=2)
		made = sequencer.enrol_ready(shadow)
		self.assertEqual(len(made), 2)
		self.assertTrue(all(not frappe.db.get_value("Excom AI Enrollment", e, "lead") for e in made), "no Lead in Shadow")
		self.assertTrue(frappe.db.exists("Excom AI Task", {"agent": shadow.name, "kind": "write_sequence"}))
		live = self.agent()
		self.ready_people(live, n=1, per_company=2)
		made = sequencer.enrol_ready(live)
		self.assertEqual(len(made), 1, "one person per company")
		self.assertTrue(frappe.db.get_value("Excom AI Enrollment", made[0], "lead"))
		self.assertEqual(sequencer.enrol_ready(live), [], "the company is already enrolled")

	def test_enrolling_stays_within_todays_room(self):
		a = self.agent(warm_days=0, cap=40)  # first warm-up day: 5, less what agents sent from it today
		self.ready_people(a, n=7)
		room = sequencer.room_today(a)
		self.assertLessEqual(room, 5)
		self.assertEqual(len(sequencer.enrol_ready(a)), min(7, room))

	def test_going_live_writes_again_for_people_enrolled_in_shadow(self):
		a = self.agent(status="Shadow")
		person = self.ready_people(a, n=1)[0]
		[old] = sequencer.enrol_ready(a)
		self.assertEqual(frappe.db.get_value("Excom AI Enrollment", old, "shadow"), 1)
		# enrolled before the mark existed, as on sites today: its Shadow drafts are what tell
		frappe.db.set_value("Excom AI Enrollment", old, "shadow", 0)
		t = frappe.get_doc("Excom AI Task", tasks.add(a.name, "echo", dedupe_key=f"seq{self.n}"))
		drafts = [proposals.propose(t, a, "send_email", policy_action="first_email" if s == 1 else "follow_up_email",
			payload={"subject": f"paso {s}", "body": "Hola."}, enrollment=old, step=s, kind="Sequence",
			to_email=person.email, channel_account=self.box.name) for s in (1, 2, 3)]
		self.assertEqual({frappe.db.get_value("Excom AI Proposal", d, "status") for d in drafts}, {"Shadow"})

		a.db_set("status", "Live")
		a = frappe.get_doc("Excom AI Agent", a.name)
		sequencer.plan(a)
		row = frappe.db.get_value("Excom AI Enrollment", old, ["status", "stop_reason", "shadow"], as_dict=True)
		self.assertEqual((row.status, row.shadow), ("Stopped", 1))
		self.assertIn("Shadow", row.stop_reason)
		# the Shadow drafts stay as they were, for the comparison
		self.assertEqual({frappe.db.get_value("Excom AI Proposal", d, "status") for d in drafts}, {"Shadow"})
		# a writing task still queued for the closed enrolment writes nothing
		from excom.excom_ai import writer

		w = frappe.get_doc("Excom AI Task", tasks.add(a.name, "write_sequence", subject=("Excom AI Enrollment", old)))
		self.assertIn("stopped", writer.write_sequence(w, a))
		self.assertEqual(frappe.db.count("Excom AI Proposal", {"enrollment": old}), 3)
		new = frappe.get_all("Excom AI Enrollment", {"agent": a.name, "company": person.company, "status": "Active"},
			["name", "lead", "shadow"])
		self.assertEqual(len(new), 1, "the company is enrolled again, under Live")
		self.assertTrue(new[0].lead, "Live makes the Lead")
		self.assertEqual(new[0].shadow, 0)
		self.assertTrue(frappe.db.exists("Excom AI Task", {"agent": a.name, "kind": "write_sequence",
			"subject_name": new[0].name}), "its sequence is written fresh")
		sequencer.plan(frappe.get_doc("Excom AI Agent", a.name))
		self.assertEqual(frappe.db.count("Excom AI Enrollment", {"agent": a.name, "company": person.company}), 2,
			"running again changes nothing")

	def test_a_live_enrolment_is_never_closed_as_shadow(self):
		a = self.agent()
		enr, _person, props = self.enrolled(a)
		self.assertNotEqual(frappe.db.get_value("Excom AI Proposal", props[1], "status"), "Shadow")
		sequencer.plan(a)
		self.assertEqual(frappe.db.get_value("Excom AI Enrollment", enr.name, ["status", "shadow"]), ("Active", 0))

	# ---- sending

	def enrolled(self, agent):
		person = self.ready_people(agent, n=1)[0]
		[enr] = sequencer.enrol_ready(agent, limit=1)
		enr = frappe.get_doc("Excom AI Enrollment", enr)
		t = frappe.get_doc("Excom AI Task", tasks.add(agent.name, "echo", dedupe_key=f"seq{self.n}"))
		props = {}
		for step in (1, 2, 3):
			props[step] = proposals.propose(t, agent, "send_email", policy_action="first_email" if step == 1 else "follow_up_email",
				payload={"subject": f"paso {step}", "body": "Hola. ¿Le interesa el catálogo?"}, enrollment=enr.name, step=step,
				kind="Sequence", to_email=person.email, channel_account=self.box.name)
		return enr, person, props

	def fake_send(self, thread, to, subject, body_html, **kw):
		m = frappe.get_doc({"doctype": "Excom Message", "thread": thread, "channel": "email", "account": self.box.name,
			"account_doctype": "Excom Channel Account", "omni_identity": frappe.db.get_value("Excom Thread", thread, "omni_identity"),
			"direction": "Outbound", "message_type": "Email", "content_text": subject, "delivery_status": "Sent",
			"created_by_user": frappe.session.user}).insert(ignore_permissions=True)
		self.sent.append((to, subject, kw.get("extra_headers")))
		return m.name

	def test_approval_waits_for_the_sender_and_follow_ups_keep_their_order(self):
		a = self.agent()
		enr, _person, props = self.enrolled(a)
		frappe.set_user(OWNER)
		for step in (1, 2, 3):
			self.assertEqual(proposals.decide(props[step], "approve"), "Approved", "approving a send does not send it")
		frappe.set_user("Administrator")
		self.sent = []
		with patch("excom.excom.channels.email.outbound.send_email_reply", side_effect=self.fake_send), \
				patch.object(sequencer, "in_window", return_value=True):
			proposals.execute(props[2])
			self.assertEqual(frappe.db.get_value("Excom AI Proposal", props[2], "status"), "Approved")
			self.assertIn("step 1", frappe.db.get_value("Excom AI Proposal", props[2], "hold_reason"))
			proposals.execute(props[1])
			self.assertEqual(frappe.db.get_value("Excom AI Proposal", props[1], "status"), "Sent")
			proposals.execute(props[2])
		self.assertEqual(len(self.sent), 1, "step 2 waits its business days after step 1")
		row = frappe.db.get_value("Excom AI Proposal", props[2], ["status", "send_at", "hold_reason"], as_dict=True)
		self.assertEqual(row.status, "Approved")
		self.assertGreater(row.send_at, now_datetime())
		self.assertIn("List-Unsubscribe", self.sent[0][2])
		enr.reload()
		self.assertEqual((enr.current_step, bool(enr.thread)), (1, True))
		self.assertEqual(frappe.db.get_value("Excom Thread", enr.thread, ["ai_agent", "ai_mode"]), (a.name, "Handle"))

	def test_outside_hours_and_over_the_cap_it_waits(self):
		a = self.agent(warm_days=0, cap=40)
		_enr, _person, props = self.enrolled(a)
		frappe.db.set_value("Excom AI Proposal", props[1], "status", "Approved")
		with patch.object(sequencer, "in_window", return_value=False), \
				patch("excom.excom.channels.email.outbound.send_email_reply") as send:
			proposals.execute(props[1])
		send.assert_not_called()
		self.assertIn("office hours", frappe.db.get_value("Excom AI Proposal", props[1], "hold_reason"))
		with patch.object(sequencer, "in_window", return_value=True), patch.object(mail, "room", return_value=0), \
				patch("excom.excom.channels.email.outbound.send_email_reply") as send:
			proposals.execute(props[1])
		send.assert_not_called()
		self.assertIn("share for today", frappe.db.get_value("Excom AI Proposal", props[1], "hold_reason"))

	def test_a_reply_stops_the_whole_company(self):
		a = self.agent()
		enr, person, props = self.enrolled(a)
		second = frappe.get_doc({"doctype": "Excom AI Enrollment", "agent": a.name, "sequence": enr.sequence, "company": enr.company,
			"status": "Active"}).insert(ignore_permissions=True)
		frappe.db.set_value("Excom AI Enrollment", enr.name, "thread", None)
		from excom.excom.services.thread_service import upsert_thread

		thread = upsert_thread(frappe.db.get_value("Omni Identity", {"primary_email": person.email}), "email", self.box.name)
		enr.db_set("thread", thread)
		frappe.db.commit()
		inbound.on_inbound({"kind": "email", "channel": "email", "thread": thread, "text": "Gracias, no por ahora",
			"message": None, "payload": {}})
		self.assertEqual(frappe.db.get_value("Excom AI Enrollment", second.name, "status"), "Replied")
		self.assertEqual(frappe.db.get_value("Excom AI Company", enr.company, "company_stop"), 1)
		frappe.db.set_value("Excom AI Proposal", props[1], "status", "Approved")
		proposals.execute(props[1])
		self.assertEqual(frappe.db.get_value("Excom AI Proposal", props[1], "status"), "Cancelled")

	def test_send_due_is_paced(self):
		a = self.agent()
		_enr, _person, props = self.enrolled(a)
		frappe.db.set_value("Excom AI Proposal", props[1], "status", "Approved")
		t = tasks.add(a.name, "send_due", dedupe_key="paced")
		frappe.db.set_value("Excom AI Task", t, "status", "Running")
		frappe.db.commit()
		self.sent = []
		with patch("excom.excom.channels.email.outbound.send_email_reply", side_effect=self.fake_send), \
				patch.object(sequencer, "in_window", return_value=True), patch("time.sleep"):
			from excom.excom_ai.engine import runner

			runner.run_task(t)
		self.assertIn("1 sent", frappe.db.get_value("Excom AI Task", t, "outcome"))
		self.assertIn("excom.excom_ai.sequencer", registry.MODULES)

	def test_dry_run_follows_windows_waits_and_the_warm_up(self):
		a = self.agent(warm_days=0, cap=40)
		self.ready_people(a, n=7)
		sequencer.enrol_ready(a, limit=7)
		plan = sequencer.dry_run(a.name, days=30)
		firsts = [p for p in plan if p["step"] == 1 and p["send_at"]]
		days = {}
		for p in firsts:
			days.setdefault(p["send_at"][:10], 0)
			days[p["send_at"][:10]] += 1
		self.assertLessEqual(max(days.values()), 8, "the warm-up spreads first emails over the days")
		for p in plan:
			if p["send_at"]:
				self.assertTrue(sequencer.in_window(p["send_at"], p["zone"]))
		by_enr = {}
		for p in plan:
			by_enr.setdefault(p["enrollment"], {})[p["step"]] = p["send_at"]
		for steps in by_enr.values():
			if steps.get(1) and steps.get(2):
				self.assertGreater(steps[2], steps[1])

	# ---- "Email only named people" (People Finder)

	def person_at(self, agent, local, source, inbox=0, seniority=None, status="Ready"):
		type(self).pf = getattr(type(self), "pf", 0) + 1
		c = frappe.get_doc({"doctype": "Excom AI Company", "company_name": f"QA Seq PF {self.n}-{self.pf}",
			"domain": f"pf{self.n}-{self.pf}.qa-seq.example", "country": "Mexico", "agent": agent.name, "status": "Contacts found",
			"fit_score": 90}).insert(ignore_permissions=True)
		return frappe.get_doc({"doctype": "Excom AI Person", "company": c.name, "email": f"{local}@{c.domain}", "is_inbox": inbox,
			"seniority": seniority, "email_source": source, "email_status": "Verified", "status": status,
			"language": "es"}).insert(ignore_permissions=True)

	def test_named_people_only_enrols_people_finder_people_and_nobody_else(self):
		from excom.excom_ai import research

		for ticked in (1, 0):
			a = self.agent(status="Shadow")
			a.db_set("people_finder_only", ticked)
			a.reload()
			people = {
				"info": self.person_at(a, "info", "Published"),  # a shared inbox by its name alone
				"ventas.mx": self.person_at(a, "ventas.mx", "Apollo"),
				"compras2": self.person_at(a, "compras2", "Prospeo"),
				"marked inbox": self.person_at(a, "maria", "Apollo", inbox=1),
				"inbox seniority": self.person_at(a, "pedro", "Prospeo", seniority="Inbox"),
				"guessed": self.person_at(a, "john.smith", "Pattern"),
				"from a website": self.person_at(a, "luis.gomez", "Published"),
				"apollo": self.person_at(a, "jane.doe", "Apollo"),
				"prospeo": self.person_at(a, "ana.ruiz", "Prospeo"),
			}
			made = sequencer.enrol_ready(a, limit=20)
			enrolled = {frappe.db.get_value("Excom AI Enrollment", e, "person") for e in made}
			if ticked:
				self.assertEqual(enrolled, {people["apollo"].name, people["prospeo"].name}, "only named people from the People Finder")
				for key in ("info", "ventas.mx", "compras2", "marked inbox", "inbox seniority"):
					self.assertIn("shared inbox", research.not_a_named_person(people[key].email))
				self.assertIn("Pattern", research.not_a_named_person(people["guessed"].email))
			else:
				self.assertEqual(enrolled, {p.name for p in people.values()}, "unticked: everyone ready, as before")

	def test_named_people_only_checks_drafts_and_refuses_at_send_but_never_replies(self):
		from excom.excom_ai import checks

		a = self.agent()
		enr, person, props = self.enrolled(a)  # a shared inbox (p0@, is_inbox), enrolled while the box was off
		ok, _why = checks._named_person(a, person.email, "Sequence", None)
		self.assertTrue(ok, "box off: not required")
		a.db_set("people_finder_only", 1)
		a.reload()
		ok, why = checks._named_person(a, person.email, "Sequence", None)
		self.assertFalse(ok)
		self.assertIn("shared inbox", why)
		self.assertTrue(checks._named_person(a, "info@buyer.qa-seq.example", "Reply", None)[0],
			"a buyer who wrote in from info@ is answered")
		apollo = self.person_at(a, "jane.doe", "Apollo")
		self.assertTrue(checks._named_person(a, apollo.email, "Sequence", None)[0])
		frappe.db.set_value("Excom AI Proposal", props[1], "status", "Approved")
		with patch("excom.excom.channels.email.outbound.send_email_reply") as send, \
				patch.object(sequencer, "in_window", return_value=True):
			proposals.execute(props[1])
		send.assert_not_called()
		row = frappe.db.get_value("Excom AI Proposal", props[1], ["status", "hold_reason", "error"], as_dict=True)
		self.assertEqual(row.status, "Cancelled")
		self.assertIn("People Finder", (row.hold_reason or "") + (row.error or ""))

	def test_named_people_only_research_keeps_other_addresses_but_not_ready(self):
		from excom.excom_ai import research

		a = self.agent(status="Shadow")
		a.db_set("people_finder_only", 1)
		a.reload()
		guessed = self.person_at(a, "john.smith", "Pattern", status="New")
		apollo = self.person_at(a, "jane.doe", "Apollo", status="New")
		with patch.object(research.tools, "available", side_effect=lambda k: k == "zerobounce"), \
				patch.object(research.tools, "use", return_value={"status": "Verified"}):
			for p in (guessed, apollo):
				research.verify_email(frappe._dict(subject_name=p.name, name=None), a)
		self.assertEqual(frappe.db.get_value("Excom AI Person", guessed.name, ["email_status", "status"]), ("Verified", "New"),
			"kept for reference, never ready")
		self.assertEqual(frappe.db.get_value("Excom AI Person", apollo.name, "status"), "Ready")

	def test_named_people_only_needs_a_people_finder_switched_on(self):
		from excom.excom_ai import tools
		from excom.excom_ai.builder import readiness

		a = self.agent(status="Shadow")
		self.assertTrue(readiness.people_finder(a, {})[0], "box off: nothing needed")
		a.db_set("people_finder_only", 1)
		a.reload()
		with patch.object(tools, "available", return_value=False):
			ok, why = readiness.people_finder(a, {})
		self.assertFalse(ok)
		self.assertIn("email nobody", why)
		with patch.object(tools, "available", side_effect=lambda k: k == "prospeo"):
			self.assertEqual(readiness.people_finder(a, {}), (True, "Emails only named people found by Prospeo."))
