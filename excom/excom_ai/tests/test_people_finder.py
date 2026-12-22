"""HLD-009: the People Finder. Apollo and Prospeo adapters (HTTP scripted, never the network), the
research step `find_people`, what a person without an address may and may not do, what is charged,
and the Find people button on Leads."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from excom.excom.tests.fixtures import purge_users
from excom.excom_ai import mail, people_finder, research, tools
from excom.excom_ai.engine import ownership, runner, tasks
from excom.excom_ai.tools import people as pt

OWNER = "qa.pf.owner@example.com"
OUTSIDER = "qa.pf.outsider@example.com"
TEAM = "QA People Desk"
DOMAIN = "acme.qa-pf.example"
LEAD_DOMAIN = "buyer.qa-pf.example"  # its own: a lead at DOMAIN would rightly exclude the research company


class Resp:
	def __init__(self, status, data):
		self.status_code, self._data = status, data

	def json(self):
		if isinstance(self._data, (dict, list)):
			return self._data
		raise ValueError("not json")


def post(status, data):
	return patch.object(pt.requests, "post", return_value=Resp(status, data))


class TestAdapters(FrappeTestCase):
	"""Request shapes, mapping, no-match and what is charged."""

	def tool(self, cls):
		record = frappe._dict(name=cls.key, label=cls.key)
		inst = cls(record)
		inst.secret = lambda field="api_key": "secret-key"
		return inst

	def test_cleaning(self):
		self.assertEqual(pt.linkedin("linkedin.com/in/Maria-Lopez-12/"), "https://www.linkedin.com/in/maria-lopez-12")
		self.assertEqual(pt.linkedin("https://es.linkedin.com/in/maria"), "https://www.linkedin.com/in/maria")
		self.assertEqual(pt.linkedin("https://www.linkedin.com/in/ana-ruiz/es/"), "https://www.linkedin.com/in/ana-ruiz")
		self.assertEqual(pt.linkedin("https://www.linkedin.com/in/José-Pérez"), "https://www.linkedin.com/in/josé-pérez")
		for bad in ("https://www.linkedin.com/company/acme", "https://evil.example/in/x", "javascript:alert(1)", ""):
			self.assertIsNone(pt.linkedin(bad), bad)
		self.assertIsNone(pt.email("email_not_unlocked@domain.com"))
		self.assertIsNone(pt.email("lucia.nuñez@acme.mx"))  # Frappe would refuse to store it
		self.assertEqual(pt.email(" Ana.Ruiz@Acme.MX "), "ana.ruiz@acme.mx")
		self.assertEqual(pt.clean("Jefe\x00 de\nCompras  " * 3, 20), "Jefe de Compras Jefe")
		ranked = pt.rank([pt._candidate("Apollo", "1", "A", None, None, "Marketing Director", "director"),
			pt._candidate("Apollo", "2", "B", None, None, "Gerente de Compras", "manager"),
			pt._candidate("Apollo", "3", "C", None, None, "Owner", "owner")], ["compras", "owner"])
		self.assertEqual([c["external_id"] for c in ranked], ["2", "3", "1"])

	def test_apollo_search_and_enrich(self):
		apollo = self.tool(pt.Apollo)
		with post(200, {"people": [{"id": "a1", "first_name": "Carlos", "last_name_obfuscated": "Ra***z",
				"name": "Carlos Ra***z", "title": "Jefe de Compras", "seniority": "manager", "has_email": True}]}) as p:
			out = apollo.search("https://www.acme.mx/", ["compras"], limit=5)
		self.assertEqual(p.call_args.args[0], "https://api.apollo.io/api/v1/mixed_people/api_search")
		self.assertEqual(p.call_args.kwargs["headers"]["x-api-key"], "secret-key")
		self.assertEqual(p.call_args.kwargs["json"]["q_organization_domains_list"], ["acme.mx"])
		self.assertEqual((out[0]["full_name"], out[0]["last_name"], out[0]["seniority"]), ("Carlos", None, "Manager"))
		self.assertEqual(apollo.charged, 0.0)
		with post(200, {"person": {"id": "a1", "first_name": "Carlos", "last_name": "Ramírez", "title": "Jefe de Compras",
				"linkedin_url": "http://www.linkedin.com/in/carlos-r", "email": "Carlos@Acme.mx", "email_status": "verified"}}) as p:
			person = apollo.enrich(external_id="a1")
		body = p.call_args.kwargs["json"]
		self.assertEqual((body["id"], body["reveal_phone_number"], body["reveal_personal_emails"]), ("a1", False, False))
		self.assertEqual((person["email"], person["email_status"], person["linkedin_url"]),
			("carlos@acme.mx", "Verified", "https://www.linkedin.com/in/carlos-r"))
		self.assertEqual(apollo.charged, pt.APOLLO_CREDIT)
		with post(200, {"person": None}):
			self.assertIsNone(apollo.enrich(linkedin_url="https://www.linkedin.com/in/nobody"))
		self.assertEqual(apollo.charged, 0.0)
		with post(200, {"person": {"id": "a2", "first_name": "X", "email": "email_not_unlocked@domain.com",
				"email_status": "verified"}}):
			self.assertIsNone(apollo.enrich(external_id="a2")["email"])
		with self.assertRaises(tools.ToolRefused):
			apollo.enrich(first_name="Ana")  # not enough to look anyone up

	def test_apollo_company_search(self):
		"""Find the website: a company by name and country; one page is one credit, whatever it holds."""
		apollo = self.tool(pt.Apollo)
		with post(200, {"organizations": [{"id": "o1", "name": "Juguetes del Norte S.A. de C.V.",
				"website_url": "http://www.juguetesdelnorte.com.mx", "primary_domain": "juguetesdelnorte.com.mx",
				"linkedin_url": "http://www.linkedin.com/company/jdn"}, {"id": "o2", "name": "No Site"}]}) as p:
			out = apollo.find_company("JUGUETES DEL NORTE SA DE CV", "Mexico")
		self.assertEqual(p.call_args.args[0], "https://api.apollo.io/api/v1/mixed_companies/search")
		body = p.call_args.kwargs["json"]
		self.assertEqual((body["q_organization_name"], body["organization_locations"]), ("JUGUETES DEL NORTE SA DE CV", ["Mexico"]))
		self.assertEqual(out, [{"external_id": "o1", "name": "Juguetes del Norte S.A. de C.V.", "domain": "juguetesdelnorte.com.mx",
			"website": "https://juguetesdelnorte.com.mx"}])  # a company with no site is no answer
		self.assertEqual(apollo.charged, pt.APOLLO_CREDIT)
		with post(200, {"organizations": []}):
			self.assertEqual(apollo.find_company("Nobody At All", None), [])
		self.assertEqual(apollo.charged, pt.APOLLO_CREDIT)
		with self.assertRaises(tools.ToolRefused):
			apollo.find_company("  ", "Mexico")

	def test_company_names_are_compared_without_legal_forms_or_accents(self):
		self.assertEqual(research.same_company("JUGUETES DEL NORTE SA DE CV", "Juguetes del Norte S.A. de C.V."), 1.0)
		self.assertEqual(research.same_company("Distribuidora Ñandú S.A.C.", "DISTRIBUIDORA NANDU SAC"), 1.0)
		self.assertGreaterEqual(research.same_company("Tai Loy SA", "Tai Loy"), 0.88)
		self.assertLess(research.same_company("Tai Loy SA", "Loyalty Partners SA"), 0.88)
		self.assertLess(research.same_company("Comercial SA", "Comercial Andina SA"), 0.88)  # one common word is not a match

	def test_apollo_is_asked_by_the_name_a_company_goes_by(self):
		"""Apollo keeps only companies whose name contains the text asked for, so the legal form, trade words and
		the country at either end of an import record's name make every search miss (prod, 2026-12-21: 13 of 13)."""
		cases = {
			("DIMERC PERU SAC", "Peru"): "DIMERC",
			("JUGUETES DEL NORTE SA DE CV", "Mexico"): "JUGUETES DEL NORTE",
			("CORPORACION FANTASIA SAC", "Peru"): "FANTASIA",
			("RAVEN HILL ENTERPRISES PVT LTD", "India"): "RAVEN HILL",
			("GRUPO FORCO COSTA RICA SA", "Costa Rica"): "FORCO",
			("DISTRIBUIDOR FEY SOCIEDAD ANONIMA CERRADA", "Peru"): "FEY",
			("ASG LOGISTICOS EIRL EMPRESA INDIVIDUAL D", "Peru"): "ASG LOGISTICOS",
			("Distribuidora Ñandú S.A.C.", None): "Ñandú",
		}
		for (name, country), expected in cases.items():
			self.assertEqual(research.search_name(name, country), expected, name)

	def test_a_match_on_the_name_a_company_goes_by_counts(self):
		self.assertEqual(research.pick_website("DIMERC PERU SAC", [{"name": "Dimerc", "domain": "dimerc.pe"}], "Peru")[0]["domain"],
			"dimerc.pe")
		self.assertEqual(research.pick_website("CORPORACION FANTASIA SAC", [{"name": "Fantasia", "domain": "fantasia.pe"}],
			"Peru")[0]["domain"], "fantasia.pe")
		# another company that shares a trade word is still not this one
		self.assertIsNone(research.pick_website("CORPORACION FANTASIA SAC", [{"name": "Corporacion Andina", "domain": "andina.pe"}],
			"Peru")[0])
		# a name of three letters or fewer is too thin to match on alone
		self.assertIsNone(research.pick_website("NSF TRADERS", [{"name": "NSF International", "domain": "nsf.org"}], "India")[0])
		# two companies going by the same name: not guessed
		self.assertIsNone(research.pick_website("DIMERC PERU SAC", [{"name": "Dimerc", "domain": "dimerc.pe"},
			{"name": "Dimerc SA", "domain": "dimerc.cl"}], "Peru")[0])

	def test_a_directory_is_never_a_companys_website(self):
		name = "OPERADORA DE CIUDAD JUAREZ SA DE CV"
		listed = [{"name": "Operadora de Ciudad Juarez", "domain": "cataloxy.mx"}]
		found, why = research.pick_website(name, listed, "Mexico")
		self.assertIsNone(found)
		self.assertIn("cataloxy.mx", why)
		for junk in ("kompass.com", "paginasamarillas.com.mx", "volza.com", "facebook.com"):
			self.assertIsNone(research.pick_website(name, [{"name": "Operadora de Ciudad Juarez", "domain": junk}], "Mexico")[0],
				junk)
		# its own site, listed beside a directory, is still found
		self.assertEqual(research.pick_website(name, [*listed, {"name": "Operadora de Ciudad Juarez", "domain": "ocj.mx"}],
			"Mexico")[0]["domain"], "ocj.mx")

	def test_apollo_account_problems_refuse_and_are_kept(self):
		apollo = self.tool(pt.Apollo)
		with patch.object(frappe.db, "set_value") as sv, post(403, {"error_details": {"code": "API_INACCESSIBLE"}}):
			with self.assertRaises(tools.ToolRefused):
				apollo.search(DOMAIN, ["compras"])
		self.assertIn("master API key", sv.call_args.args[3])
		with patch.object(frappe.db, "set_value"), post(401, "Invalid access credentials."):
			with self.assertRaises(tools.ToolRefused):
				apollo.search(DOMAIN, [])
		with post(429, {}):
			with self.assertRaises(tools.ToolRefused):
				apollo.search(DOMAIN, [])
		with post(500, {"error": "boom"}), self.assertRaises(RuntimeError):
			apollo.search(DOMAIN, [])

	def test_prospeo_search_and_enrich(self):
		prospeo = self.tool(pt.Prospeo)
		with post(200, {"error": False, "free": False, "results": [{"person": {"person_id": "p1", "first_name": "Marta",
				"last_name": "Gil", "full_name": "Marta Gil", "current_job_title": "Purchasing Director",
				"linkedin_url": "https://www.linkedin.com/in/marta-gil"}}]}) as p:
			out = prospeo.search(DOMAIN, ["purchasing"])
		self.assertEqual(p.call_args.args[0], "https://api.prospeo.io/search-person")
		self.assertEqual(p.call_args.kwargs["headers"]["X-KEY"], "secret-key")
		self.assertEqual(p.call_args.kwargs["json"]["filters"]["company"]["websites"]["include"], [DOMAIN])
		self.assertEqual((out[0]["external_id"], out[0]["linkedin_url"]), ("p1", "https://www.linkedin.com/in/marta-gil"))
		self.assertEqual(prospeo.charged, pt.PROSPEO_CREDIT)
		with post(400, {"error": True, "error_code": "NO_RESULTS"}):
			self.assertEqual(prospeo.search(DOMAIN, []), [])
		self.assertEqual(prospeo.charged, 0.0)
		with post(200, {"error": False, "free_enrichment": False, "person": {"person_id": "p1", "full_name": "Marta Gil",
				"linkedin_url": "https://www.linkedin.com/in/marta-gil", "email": {"status": "VERIFIED", "revealed": True,
				"email": "marta.gil@acme.qa-pf.example"}}}) as p:
			person = prospeo.enrich(linkedin_url="https://www.linkedin.com/in/marta-gil")
		self.assertEqual(p.call_args.kwargs["json"], {"only_verified_email": True,
			"data": {"linkedin_url": "https://www.linkedin.com/in/marta-gil"}})
		self.assertEqual((person["email"], person["email_status"]), ("marta.gil@acme.qa-pf.example", "Verified"))
		self.assertEqual(prospeo.charged, pt.PROSPEO_CREDIT)
		with post(400, {"error": True, "error_code": "NO_MATCH"}):
			self.assertIsNone(prospeo.enrich(email="who@acme.qa-pf.example"))
		self.assertEqual(prospeo.charged, 0.0)  # Prospeo does not bill a no-match
		with post(200, {"error": False, "free_enrichment": True, "person": {"person_id": "p1", "full_name": "Marta Gil",
				"email": {"status": "VERIFIED", "revealed": True, "email": "marta.gil@acme.qa-pf.example"}}}):
			prospeo.enrich(external_id="p1")
		self.assertEqual(prospeo.charged, 0.0)  # a repeat within 90 days is free
		with patch.object(frappe.db, "set_value"), post(400, {"error": True, "error_code": "INSUFFICIENT_CREDITS"}):
			with self.assertRaises(tools.ToolRefused):
				prospeo.enrich(external_id="p1")

	def test_prospeo_plain_text_account_answers_refuse(self):
		prospeo = self.tool(pt.Prospeo)
		with patch.object(frappe.db, "set_value"), post(403, "Forbidden"), self.assertRaises(tools.ToolRefused):
			prospeo.enrich(external_id="p1")

	def test_the_key_never_comes_back(self):
		prospeo = self.tool(pt.Prospeo)
		with post(400, {"error": True, "error_code": "INVALID_REQUEST", "echo": "secret-key"}):
			with self.assertRaises(RuntimeError) as e:
				prospeo.enrich(external_id="p1")
		self.assertNotIn("secret-key", str(e.exception))

	def test_budget_counts_only_what_is_billed(self):
		name = "prospeo"
		before = frappe.db.get_value("Excom AI Tool", name, ["enabled", "monthly_budget", "used_this_month"], as_dict=True)
		self.addCleanup(lambda: (frappe.db.set_value("Excom AI Tool", name, dict(before)), frappe.db.commit()))
		doc = frappe.get_doc("Excom AI Tool", name)
		doc.update({"enabled": 1, "api_key": "secret-key", "monthly_budget": 10, "used_this_month": 1})
		doc.save(ignore_permissions=True)
		with post(400, {"error": True, "error_code": "NO_MATCH"}):
			tools.use(name, "enrich", email="who@acme.qa-pf.example")
		self.assertEqual(frappe.db.get_value("Excom AI Tool", name, "used_this_month"), 1)
		with post(200, {"error": False, "person": {"person_id": "p9", "full_name": "A B", "email": {"status": "VERIFIED",
				"revealed": True, "email": "a.b@acme.qa-pf.example"}}}):
			tools.use(name, "enrich", external_id="p9")
		self.assertAlmostEqual(frappe.db.get_value("Excom AI Tool", name, "used_this_month"), 1 + pt.PROSPEO_CREDIT)
		frappe.db.set_value("Excom AI Tool", name, "used_this_month", 10)
		with self.assertRaises(tools.ToolRefused):
			tools.use(name, "enrich", external_id="p9")


def _cleanup():
	frappe.set_user("Administrator")
	agents = frappe.get_all("Excom AI Agent", {"agent_name": ["like", "QA PF%"]}, pluck="name")
	comps = frappe.get_all("Excom AI Company", {"company_name": ["like", "QA PF%"]}, pluck="name")
	frappe.db.delete("Excom AI Observation", {"company": ["in", comps or ["-"]]})
	frappe.db.delete("Excom AI Person", {"company": ["in", comps or ["-"]]})
	frappe.db.delete("Excom AI Company", {"name": ["in", comps or ["-"]]})
	for dt in ("Excom AI Task", "Excom AI Proposal"):
		frappe.db.delete(dt, {"agent": ["in", agents or ["-"]]})
	for name in agents:
		user = frappe.db.get_value("Excom AI Agent", name, "service_user")
		frappe.delete_doc("Excom AI Agent", name, force=True, ignore_permissions=True)
		if user and frappe.db.exists("User", user):
			frappe.db.delete("Excom Team Member", {"user": user})
			frappe.delete_doc("User", user, force=True, ignore_permissions=True)
	for c in frappe.db.sql_list("""SELECT DISTINCT parent FROM `tabContact Email` WHERE email_id LIKE %s""", "%qa-pf.example"):
		frappe.delete_doc("Contact", c, force=True, ignore_permissions=True)
	from excom.excom_ai.tests.test_ai_records import _delete_lead

	for lead in frappe.get_all("Lead", {"email_id": ["like", "%qa-pf.example"]}, pluck="name"):
		_delete_lead(lead)
	if frappe.db.exists("Excom Team", TEAM):
		frappe.delete_doc("Excom Team", TEAM, force=True, ignore_permissions=True)
	purge_users(OWNER, OUTSIDER)
	frappe.db.commit()


class TestFindPeople(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.flags.mute_emails = True
		_cleanup()
		for email in (OWNER, OUTSIDER):
			u = frappe.get_doc({"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0})
			u.insert(ignore_permissions=True)
			u.add_roles("Excom Agent")
		frappe.get_doc({"doctype": "Excom Team", "team_name": TEAM, "members": [{"user": OWNER, "role": "Manager"}]}).insert(
			ignore_permissions=True)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		_cleanup()
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Excom AI Settings", "enabled", 1)
		frappe.flags.excom_ai_fake_tools = True
		self.addCleanup(setattr, frappe.flags, "excom_ai_fake_tools", False)
		self.addCleanup(frappe.db.set_single_value, "Excom AI Settings", "enabled", 0)
		comps = frappe.get_all("Excom AI Company", {"company_name": ["like", "QA PF%"]}, pluck="name")
		frappe.db.delete("Excom AI Person", {"company": ["in", comps or ["-"]]})
		frappe.db.delete("Excom AI Company", {"name": ["in", comps or ["-"]]})
		frappe.db.delete("Excom AI People Suppression", {"reason": "QA PF"})
		for contact in frappe.db.sql_list("""SELECT DISTINCT parent FROM `tabContact Email` WHERE email_id LIKE %s""",
				"%qa-pf.example"):
			frappe.delete_doc("Contact", contact, force=True, ignore_permissions=True)
		frappe.cache.delete_keys("excom_ai_people")  # kept lists and shared lookups from earlier tests
		frappe.db.commit()

	def agent(self):
		name = frappe.db.get_value("Excom AI Agent", {"agent_name": "QA PF Ana"})
		if name:
			return frappe.get_doc("Excom AI Agent", name)
		a = frappe.get_doc({"doctype": "Excom AI Agent", "agent_name": "QA PF Ana", "agent_type": "Sales", "owner_user": OWNER,
			"team": TEAM, "audience": "importers", "markets": [{"country": "Mexico", "language": "es"}]}).insert(
			ignore_permissions=True)
		a.db_set("status", "Shadow")
		ownership.evaluate(frappe.get_doc("Excom AI Agent", a.name))
		frappe.db.commit()
		return frappe.get_doc("Excom AI Agent", a.name)

	def company(self, agent, domain=DOMAIN, **values):
		return frappe.get_doc({"doctype": "Excom AI Company", "company_name": f"QA PF {domain}", "domain": domain,
			"website": f"https://{domain}", "agent": agent.name, "status": "Contacts found", "fit_score": 80,
			"contacts_checked_on": frappe.utils.now_datetime(), "language": "es", **values}).insert(ignore_permissions=True)

	def run_now(self, task):
		frappe.db.set_value("Excom AI Task", task, "status", "Running")
		frappe.db.commit()
		runner.run_task(task)
		row = frappe.db.get_value("Excom AI Task", task, ["status", "outcome", "error"], as_dict=True)
		self.assertEqual(row.status, "Done", row.error)
		return row.outcome

	def people(self, company):
		return {p.first_name: p for p in frappe.get_all("Excom AI Person", {"company": company}, ["*"])}

	def test_search_then_waterfall(self):
		a = self.agent()
		c = self.company(a)
		specs = [s for s in research.plan(a) if s["kind"] == "find_people"]
		self.assertEqual([s["subject"][1] for s in specs], [c.name])
		out = self.run_now(tasks.add(a.name, "find_people", subject=("Excom AI Company", c.name)))
		self.assertIn("2 people found by Apollo", out)
		self.assertIn("Apollo listed 3, kept 2", out)  # the intern with no email is the one dropped
		people = self.people(c.name)
		self.assertEqual(set(people), {"Carlos", "Lucía"})  # the intern with no email is skipped
		carlos, lucia = people["Carlos"], people["Lucía"]
		self.assertEqual((carlos.apollo_id, carlos.email_source, carlos.provider_email_status, carlos.linkedin_url),
			("ap-1", "Apollo", "Verified", "https://www.linkedin.com/in/carlos-ramirez-qa"))
		# Apollo had Lucía's LinkedIn but no address: Prospeo found it from the LinkedIn URL
		self.assertEqual((lucia.apollo_id, lucia.prospeo_id, lucia.email_source, lucia.email),
			("ap-2", "pr-2", "Prospeo", f"lucia.nunez@{DOMAIN}"))
		self.assertTrue(frappe.db.get_value("Excom AI Company", c.name, "people_checked_on"))
		self.assertEqual(frappe.db.count("Excom AI Task", {"agent": a.name, "kind": "verify_email", "status": "Queued",
			"subject_name": ["in", [carlos.name, lucia.name]]}), 2)
		# once per company: not planned again, and a second run spends nothing
		self.assertFalse([s for s in research.plan(a) if s["kind"] == "find_people"])
		with patch.object(tools, "use") as use:
			self.assertIn("already searched", research.find_people(frappe._dict(subject_name=c.name), a))
		use.assert_not_called()

	def test_linkedin_only_person_is_kept_but_never_written_to(self):
		a = self.agent()
		c = self.company(a)
		with patch.object(pt.Prospeo, "fake_enrich", return_value=None):
			self.run_now(tasks.add(a.name, "find_people", subject=("Excom AI Company", c.name)))
		lucia = self.people(c.name)["Lucía"]
		self.assertEqual((lucia.email, lucia.linkedin_url), (None, "https://www.linkedin.com/in/lucia-nunez-qa"))
		self.assertFalse(frappe.db.exists("Excom AI Task", {"kind": "verify_email", "subject_name": lucia.name}))
		self.assertFalse([s for s in research.plan(a) if s["kind"] == "verify_email" and s["subject"][1] == lucia.name])
		self.assertIn("no address", research.verify_email(frappe._dict(subject_name=lucia.name), a))
		with self.assertRaises(frappe.ValidationError):
			research.promote(lucia.name, a)
		with self.assertRaises(frappe.ValidationError):  # an address or a LinkedIn URL, at least
			frappe.get_doc({"doctype": "Excom AI Person", "company": c.name, "first_name": "Nobody"}).insert(ignore_permissions=True)

	def test_known_people_are_updated_not_doubled(self):
		a = self.agent()
		c = self.company(a)
		frappe.get_doc({"doctype": "Excom AI Person", "company": c.name, "email": f"carlos.ramirez@{DOMAIN}",
			"email_source": "Hunter", "first_name": "Carlos", "status": "New"}).insert(ignore_permissions=True)
		self.run_now(tasks.add(a.name, "find_people", subject=("Excom AI Company", c.name)))
		rows = frappe.get_all("Excom AI Person", {"company": c.name, "first_name": "Carlos"}, ["email_source", "apollo_id",
			"linkedin_url"])
		self.assertEqual(len(rows), 1)  # the same address: the row we had gains the LinkedIn link and Apollo's id
		self.assertEqual((rows[0].email_source, rows[0].apollo_id, rows[0].linkedin_url),
			("Hunter", "ap-1", "https://www.linkedin.com/in/carlos-ramirez-qa"))

	def test_an_excluded_company_spends_nothing(self):
		a = self.agent()
		c = self.company(a, domain="dnc.qa-pf.example")
		settings = frappe.get_single("Excom AI Settings")
		settings.append("dnc_domains", {"domain": "dnc.qa-pf.example", "reason": "Competitor"})
		settings.save(ignore_permissions=True)
		self.addCleanup(lambda: (frappe.db.delete("Excom AI DNC Domain", {"domain": "dnc.qa-pf.example"}), frappe.db.commit()))
		with patch.object(tools, "use") as use:
			out = research.find_people(frappe._dict(subject_name=c.name), a)
		use.assert_not_called()
		self.assertIn("excluded", out)

	def test_provider_refusals_fall_through_and_never_fail_the_task(self):
		a = self.agent()
		c = self.company(a)
		with patch.object(pt.Apollo, "fake_search", side_effect=tools.ToolRefused("no master key")):
			out = self.run_now(tasks.add(a.name, "find_people", subject=("Excom AI Company", c.name)))
		self.assertIn("by Prospeo", out)
		self.assertEqual(self.people(c.name)["Marta"].prospeo_id, "pr-1")
		c2 = self.company(a, domain="b.qa-pf.example")
		with patch.object(pt.Apollo, "fake_enrich", side_effect=RuntimeError("Apollo: HTTP 500")):
			out = self.run_now(tasks.add(a.name, "find_people", subject=("Excom AI Company", c2.name)))
		self.assertTrue(frappe.db.get_value("Excom AI Company", c2.name, "people_checked_on"))

	def test_verified_by_the_provider_only_when_no_verifier_answered(self):
		a = self.agent()
		c = self.company(a)
		p = frappe.get_doc({"doctype": "Excom AI Person", "company": c.name, "email": f"x.y@{DOMAIN}", "first_name": "X",
			"email_source": "Apollo", "provider_email_status": "Verified", "status": "New"}).insert(ignore_permissions=True)
		frappe.flags.excom_ai_fake_tools = False
		with patch.object(tools, "available", return_value=False):
			research.verify_email(frappe._dict(subject_name=p.name), a)
		row = frappe.db.get_value("Excom AI Person", p.name, ["email_status", "verified_by", "status"], as_dict=True)
		self.assertEqual((row.email_status, row.verified_by, row.status), ("Verified", "Apollo", "Ready"))
		frappe.db.set_value("Excom AI Person", p.name, {"email_status": "Unknown", "status": "New"})
		with patch.object(tools, "available", side_effect=lambda k: k == "reoon"), patch.object(tools, "use",
				return_value={"status": "Invalid"}):
			research.verify_email(frappe._dict(subject_name=p.name), a)
		self.assertEqual(frappe.db.get_value("Excom AI Person", p.name, ["email_status", "verified_by"]), ("Invalid", "Reoon"))

	def test_research_is_not_repeated_every_tick(self):
		# Kiara on GGIL, 17-11: domain-less companies and unverifiable addresses were planned again on every tick
		a = self.agent()
		bare = self.company(a, domain=None, company_name="QA PF no domain", website=None, status="Profiled",
			contacts_checked_on=None)
		self.assertFalse([s for s in research.plan(a) if s["kind"] == "find_contacts" and s["subject"][1] == bare.name])
		c = self.company(a)
		p = frappe.get_doc({"doctype": "Excom AI Person", "company": c.name, "email": f"nobody.checks@{DOMAIN}",
			"first_name": "Nobody", "email_source": "Hunter", "status": "New"}).insert(ignore_permissions=True)
		self.assertTrue([s for s in research.plan(a) if s["kind"] == "verify_email" and s["subject"][1] == p.name])
		frappe.flags.excom_ai_fake_tools = False
		with patch.object(tools, "available", return_value=False):
			research.verify_email(frappe._dict(subject_name=p.name), a)
		row = frappe.db.get_value("Excom AI Person", p.name, ["email_status", "verified_on", "check_tried_on"], as_dict=True)
		self.assertEqual((row.email_status, row.verified_on), ("Unknown", None))  # nobody verified it
		self.assertTrue(row.check_tried_on)
		with patch.object(tools, "available", return_value=False):
			self.assertFalse([s for s in research.plan(a) if s["kind"] == "verify_email" and s["subject"][1] == p.name])
		# a month on, it is tried again
		frappe.db.set_value("Excom AI Person", p.name, "check_tried_on", frappe.utils.add_days(frappe.utils.now_datetime(), -31))
		self.assertTrue([s for s in research.plan(a) if s["kind"] == "verify_email" and s["subject"][1] == p.name])

	# ── find the website (2026-12-20: 410 of Kiara's 430 Volza companies had none) ──

	def apollo_budget(self, budget):
		"""Lookups need a monthly budget on Apollo: the record is made or set here, and put back after."""
		if not frappe.db.exists("Excom AI Tool", "apollo"):
			frappe.get_doc({"doctype": "Excom AI Tool", "tool_key": "apollo", "label": "Apollo", "tier": "paid"}).insert(
				ignore_permissions=True)
			self.addCleanup(frappe.delete_doc, "Excom AI Tool", "apollo", force=True, ignore_permissions=True)
		else:
			before = frappe.db.get_value("Excom AI Tool", "apollo", "monthly_budget")
			self.addCleanup(frappe.db.set_value, "Excom AI Tool", "apollo", "monthly_budget", before, update_modified=False)
		frappe.db.set_value("Excom AI Tool", "apollo", "monthly_budget", budget, update_modified=False)

	def bare(self, agent, name="QA PF Juguetes del Norte SA de CV", **values):
		if not getattr(self, "_budget_set", False):
			self.apollo_budget(10)
			self._budget_set = True
		values = {"website": None, "status": "Profiled", "fit_score": 55, "contacts_checked_on": None, "country": "Mexico",
			**values}
		return self.company(agent, domain=None, company_name=name, **values)

	def apollo_finds(self, *orgs):
		return patch.object(pt.Apollo, "fake_find_company", return_value=[
			{"external_id": f"o{i}", "name": n, "domain": d, "website": f"https://{d}"} for i, (n, d) in enumerate(orgs)])

	def looked_up(self, agent):
		return [s["subject"][1] for s in research.plan(agent) if s["kind"] == "find_website"]

	def test_a_company_without_a_website_gets_one_from_apollo(self):
		a = self.agent()
		c = self.bare(a)
		self.assertIn(c.name, self.looked_up(a))
		with self.apollo_finds(("QA PF Juguetes del Norte S.A. de C.V.", "juguetes.qa-pf.example")) as find:
			out = self.run_now(tasks.add(a.name, "find_website", subject=("Excom AI Company", c.name)))
		# asked by the name without its legal form: Apollo keeps only names that contain the text asked for
		self.assertEqual(find.call_args.kwargs, {"name": "QA PF Juguetes del Norte", "country": "Mexico"})
		self.assertIn("juguetes.qa-pf.example", out)
		row = frappe.db.get_value("Excom AI Company", c.name, ["domain", "website", "status", "website_lookup",
			"website_checked_on", "research_notes"], as_dict=True)
		self.assertEqual((row.domain, row.website, row.website_lookup), ("juguetes.qa-pf.example",
			"https://juguetes.qa-pf.example", "Found"))
		self.assertEqual(row.status, "New")  # read and scored again, then contacts and people as usual
		self.assertIn("found by Apollo", row.research_notes)
		self.assertNotIn(c.name, self.looked_up(a))
		self.assertIn(c.name, [s["subject"][1] for s in research.plan(a) if s["kind"] == "profile_company"])

	def test_no_close_match_is_said_and_never_paid_for_again(self):
		a = self.agent()
		c = self.bare(a)
		with self.apollo_finds(("Something Else Ltd", "else.qa-pf.example")):
			out = self.run_now(tasks.add(a.name, "find_website", subject=("Excom AI Company", c.name)))
		self.assertIn("no website found", out)
		row = frappe.db.get_value("Excom AI Company", c.name, ["domain", "status", "website_lookup", "research_notes"],
			as_dict=True)
		self.assertEqual((row.domain, row.status, row.website_lookup), (None, "Profiled", "Not found"))
		self.assertIn("Apollo", row.research_notes)
		self.assertNotIn(c.name, self.looked_up(a))
		with patch.object(tools, "use") as use:
			self.assertIn("already looked up", research.find_website(frappe._dict(subject_name=c.name), a))
		use.assert_not_called()

	def test_two_equal_matches_are_not_guessed(self):
		a = self.agent()
		c = self.bare(a)
		with self.apollo_finds(("Juguetes del Norte SA", "a.qa-pf.example"), ("Juguetes del Norte SAC", "b.qa-pf.example")):
			self.run_now(tasks.add(a.name, "find_website", subject=("Excom AI Company", c.name)))
		row = frappe.db.get_value("Excom AI Company", c.name, ["domain", "website_lookup", "research_notes"], as_dict=True)
		self.assertEqual((row.domain, row.website_lookup), (None, "Not found"))
		self.assertIn("more than one", row.research_notes)

	def test_a_website_another_company_has_or_a_social_page_is_not_taken(self):
		a = self.agent()
		self.company(a, domain="taken.qa-pf.example", company_name="QA PF Taken")
		c = self.bare(a)
		with self.apollo_finds(("QA PF Juguetes del Norte", "taken.qa-pf.example")):
			self.run_now(tasks.add(a.name, "find_website", subject=("Excom AI Company", c.name)))
		row = frappe.db.get_value("Excom AI Company", c.name, ["domain", "research_notes"], as_dict=True)
		self.assertIsNone(row.domain)
		self.assertIn("QA PF Taken", row.research_notes)
		c2 = self.bare(a, name="QA PF Fiesta Mayor")
		with self.apollo_finds(("QA PF Fiesta Mayor", "facebook.com")):
			self.run_now(tasks.add(a.name, "find_website", subject=("Excom AI Company", c2.name)))
		self.assertIsNone(frappe.db.get_value("Excom AI Company", c2.name, "domain"))

	def test_only_companies_worth_contacting_are_looked_up_while_apollo_is_on(self):
		a = self.agent()
		low = self.bare(a, name="QA PF Low Fit", fit_score=25)
		gone = self.bare(a, name="QA PF Excluded", status="Excluded", exclusion_reason="Poor fit")
		good = self.bare(a, name="QA PF Good Fit")
		planned = self.looked_up(a)
		self.assertIn(good.name, planned)
		self.assertNotIn(low.name, planned)
		self.assertNotIn(gone.name, planned)
		with patch.object(tools, "available", side_effect=lambda k: k != "apollo"):
			self.assertEqual(self.looked_up(a), [])

	def test_a_refusal_spends_nothing_and_is_tried_again_the_next_day(self):
		a = self.agent()
		c = self.bare(a)
		with patch.object(pt.Apollo, "fake_find_company", side_effect=tools.ToolRefused("budget spent")):
			out = self.run_now(tasks.add(a.name, "find_website", subject=("Excom AI Company", c.name)))
		self.assertIn("budget spent", out)
		self.assertEqual(frappe.db.get_value("Excom AI Company", c.name, "website_lookup"), "Refused")
		self.assertNotIn(c.name, self.looked_up(a))  # not on every tick
		frappe.db.set_value("Excom AI Company", c.name, "website_checked_on",
			frappe.utils.add_days(frappe.utils.now_datetime(), -2))
		self.assertIn(c.name, self.looked_up(a))

	# ── no credit spent where it cannot help ──

	def lookup(self, agent, company):
		return self.run_now(tasks.add(agent.name, "find_website", subject=("Excom AI Company", company.name)))

	def test_no_lookup_until_apollo_has_a_monthly_budget(self):
		a = self.agent()
		c = self.bare(a)
		self.apollo_budget(0)
		self.assertNotIn(c.name, self.looked_up(a))
		self.assertFalse(research.summary(a.name)["websites"]["budget"])
		self.apollo_budget(10)
		self.assertIn(c.name, self.looked_up(a))

	def test_companies_missed_by_the_long_name_search_are_looked_up_again(self):
		"""Patch: the companies the full-name search found nothing for are looked up again by the short name; a
		company Apollo did answer about (a near name, two of a name) or a name too general is left as it is."""
		from excom.patches.v1_0 import apollo_retry_short_names

		a = self.agent()
		missed = self.bare(a, name="QA PF Dimerc Peru SAC", country="Peru", website_lookup="Not found",
			research_notes="Website: Apollo found no clear match (no company of that name).")
		near = self.bare(a, name="QA PF Fantasia SAC", country="Peru", website_lookup="Not found",
			research_notes="Website: Apollo found no clear match (the nearest was Fantasia Toys).")
		general = self.bare(a, name="QA PF Multi Center SRL", website_lookup="Not found",
			research_notes="Website: the name is too general to look up in Apollo; add the website by hand.")
		apollo_retry_short_names.execute()
		looked = dict(frappe.get_all("Excom AI Company", {"name": ["in", (missed.name, near.name, general.name)]},
			["name", "website_lookup"], as_list=True))
		self.assertEqual(looked, {missed.name: None, near.name: "Not found", general.name: "Not found"})
		self.assertIn(missed.name, self.looked_up(a))

	def test_a_name_too_general_to_match_is_not_paid_for(self):
		a = self.agent()
		c = self.bare(a, name="QA PF Enterprises Pvt Ltd")
		with patch.object(pt.Apollo, "fake_find_company") as find:
			out = self.lookup(a, c)
		find.assert_not_called()
		self.assertIn("too general", out)
		self.assertEqual(frappe.db.get_value("Excom AI Company", c.name, "website_lookup"), "Not found")

	def test_the_same_name_in_the_same_country_is_looked_up_once(self):
		a = self.agent()
		first = self.bare(a, name="QA PF Juguetes del Norte SA")
		with self.apollo_finds(("QA PF Juguetes del Norte", "jdn.qa-pf.example")):
			self.lookup(a, first)
		again = self.bare(a, name="QA PF JUGUETES DEL NORTE S.A. DE C.V.")
		with patch.object(pt.Apollo, "fake_find_company") as find:
			out = self.lookup(a, again)
		find.assert_not_called()
		self.assertIn("QA PF Juguetes del Norte SA", out)
		self.assertEqual(frappe.db.get_value("Excom AI Company", again.name, "website_lookup"), "Not found")
		elsewhere = self.bare(a, name="QA PF Juguetes del Norte", country="Peru")  # another country: another company
		self.assertIn(elsewhere.name, self.looked_up(a))

	def test_an_existing_customer_is_left_out_before_any_lookup(self):
		a = self.agent()
		customer = frappe.get_doc({"doctype": "Customer", "customer_name": "QA PF Fiestas Lima SAC",
			"customer_group": frappe.db.get_value("Customer Group", {"is_group": 0}),
			"territory": frappe.db.get_value("Territory", {"is_group": 0})}).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Customer", customer.name, force=True, ignore_permissions=True)
		c = self.bare(a, name="QA PF FIESTAS LIMA S.A.C.", country="Peru")
		with patch.object(pt.Apollo, "fake_find_company") as find:
			self.lookup(a, c)
		find.assert_not_called()
		row = frappe.db.get_value("Excom AI Company", c.name, ["status", "exclusion_reason", "customer"], as_dict=True)
		self.assertEqual((row.status, row.exclusion_reason, row.customer), ("Excluded", "Existing customer", customer.name))

	def test_a_call_that_failed_is_not_paid_for_twice(self):
		a = self.agent()
		c = self.bare(a)
		with patch.object(pt.Apollo, "fake_find_company", side_effect=RuntimeError("Apollo: HTTP 500")):
			out = self.lookup(a, c)
		self.assertIn("HTTP 500", out)
		self.assertEqual(frappe.db.get_value("Excom AI Company", c.name, "website_lookup"), "Not found")
		frappe.db.set_value("Excom AI Company", c.name, "website_checked_on", frappe.utils.add_days(frappe.utils.now_datetime(), -2))
		self.assertNotIn(c.name, self.looked_up(a))

	def test_the_research_page_counts_websites_in_plain_words(self):
		a = self.agent()
		self.company(a)
		self.bare(a, name="QA PF Waiting")
		self.bare(a, name="QA PF Found", website_lookup="Found")
		self.bare(a, name="QA PF Missing", website_lookup="Not found")
		self.bare(a, name="QA PF Low", fit_score=25)
		w = research.summary(a.name)["websites"]
		self.assertEqual((w["known"], w["waiting"], w["not_found"], w["skipped"], w["apollo"]), (1, 1, 1, 1, True))
		self.assertEqual(w["found"], 1)

	def test_footer_names_the_provider(self):
		a = self.agent()
		c = self.company(a)
		frappe.get_doc({"doctype": "Excom AI Person", "company": c.name, "email": f"f.g@{DOMAIN}", "first_name": "F",
			"email_source": "Prospeo", "status": "New"}).insert(ignore_permissions=True)
		real = frappe.db.get_value
		with patch.object(frappe.db, "get_value", side_effect=lambda dt, *args, **kw: f"F.G@{DOMAIN}"
				if dt == "Omni Identity" else real(dt, *args, **kw)):
			self.assertEqual(mail.data_source("ID-1"), "Prospeo.io")
		self.assertIn("Prospeo.io", mail.footer("ID-1", "", "Prospeo.io"))
		self.assertNotIn("contact database", mail.footer("ID-1", "", None))

	# ---- the Find people button

	def lead(self):
		existing = frappe.db.get_value("Lead", {"email_id": f"buyer@{LEAD_DOMAIN}"})
		if existing:
			return existing
		lead = frappe.get_doc({"doctype": "Lead", "first_name": "QA PF Buyer", "company_name": "QA PF Acme",
			"email_id": f"buyer@{LEAD_DOMAIN}", "lead_owner": OWNER}).insert(ignore_permissions=True)
		if lead.meta.has_field("excom_team"):
			lead.db_set("excom_team", TEAM)
		frappe.db.commit()
		return lead.name

	def test_find_and_add_people_on_a_lead(self):
		lead = self.lead()
		self.assertEqual(people_finder.record_domain("Lead", lead), LEAD_DOMAIN)
		found = people_finder.find_people("Lead", lead)
		self.assertEqual(found["provider"], "Apollo")
		names = [c["full_name"] for c in found["candidates"]]
		self.assertIn("Carlos", names)
		self.assertNotIn("Pedro", names)  # Marketing Intern: a title to skip
		carlos = next(c["pick"] for c in found["candidates"] if c["full_name"] == "Carlos")
		self.assertEqual(carlos, "Apollo:ap-1")  # the candidate's own id, never a place in a list
		with patch.object(research, "enrich_one", wraps=research.enrich_one) as enrich:
			out = people_finder.add_people("Lead", lead, frappe.as_json([carlos]))
			again = people_finder.add_people("Lead", lead, [carlos])
		self.assertEqual(enrich.call_count, 1)  # looked up once: the second add pays nothing
		self.assertEqual([a["email"] for a in out["added"]], [f"carlos.ramirez@{LEAD_DOMAIN}"])
		contact = frappe.get_doc("Contact", out["added"][0]["contact"])
		self.assertEqual(contact.ai_linkedin_url, "https://www.linkedin.com/in/carlos-ramirez-qa")
		self.assertIn("Apollo", contact.ai_found_via)
		self.assertTrue(any(l.link_doctype == "Lead" and l.link_name == lead for l in contact.links))
		self.assertTrue(again["added"][0]["reused"])  # already on file: linked, not copied
		with self.assertRaises(frappe.ValidationError):
			people_finder.add_people("Lead", lead, ["Apollo:somebody-else"])
		with self.assertRaises(frappe.ValidationError):
			people_finder.add_people("Lead", lead, [f"Apollo:{i}" for i in range(6)])
		# a new search knows the contact by LinkedIn: free from now on
		found = people_finder.find_people("Lead", lead)
		self.assertEqual(next(c["known_email"] for c in found["candidates"] if c["pick"] == carlos),
			f"carlos.ramirez@{LEAD_DOMAIN}")

	def test_only_checked_research_addresses_are_reused(self):
		a = self.agent()
		c = self.company(a)
		p = frappe.get_doc({"doctype": "Excom AI Person", "company": c.name, "email": f"guess@{DOMAIN}", "first_name": "G",
			"apollo_id": "ap-9", "email_source": "Pattern", "email_status": "Guess", "status": "New"}).insert(ignore_permissions=True)
		cand = {"provider": "Apollo", "external_id": "ap-9"}
		self.assertEqual(people_finder._known(cand), (None, None))  # a pattern guess is not handed out
		p.db_set({"email_status": "Verified", "email_source": "Hunter"})
		self.assertEqual(people_finder._known(cand), (f"guess@{DOMAIN}", "Hunter"))
		p.db_set("consent_verdict", "Blocked")
		self.assertEqual(people_finder._known(cand), (None, None))

	def test_only_picks_from_the_kept_list(self):
		lead = self.lead()
		frappe.cache.delete_value(people_finder._key("Lead", lead))
		with self.assertRaises(frappe.ValidationError):
			people_finder.add_people("Lead", lead, ["Apollo:ap-1"])

	def test_who_may_find_people(self):
		lead = self.lead()
		with self.assertRaises(frappe.ValidationError):
			people_finder.find_people("Customer", "anything")
		frappe.set_user(OUTSIDER)
		try:
			with patch("excom.excom.services.crm_visibility.is_enforced", return_value=True), \
					self.assertRaises((frappe.PermissionError, frappe.ValidationError)):
				people_finder.find_people("Lead", lead)
		finally:
			frappe.set_user("Administrator")
		frappe.db.set_single_value("Excom AI Settings", "people_on_demand", 0)
		self.addCleanup(frappe.db.set_single_value, "Excom AI Settings", "people_on_demand", 1)
		with self.assertRaises(frappe.ValidationError):
			people_finder.find_people("Lead", lead)

	def test_daily_limit(self):
		lead = self.lead()
		people_finder.find_people("Lead", lead)
		frappe.db.set_single_value("Excom AI Settings", "people_daily_per_user", 1)
		self.addCleanup(frappe.db.set_single_value, "Excom AI Settings", "people_daily_per_user", 25)
		day = frappe.cache.make_key(f"excom_ai_people_day:{frappe.session.user}:{frappe.utils.nowdate()}")
		frappe.cache.set(day, 1)
		self.addCleanup(frappe.cache.delete, day)
		with self.assertRaises(frappe.ValidationError):
			people_finder.add_people("Lead", lead, ["Apollo:ap-2"])
		self.assertEqual(frappe.cache.get(day), b"1")  # a refused call gives its count back

	# ---- review fixes (2026-11-14)

	def test_titles_are_skipped_by_whole_words(self):
		self.assertTrue(research.skipped_title("Marketing Intern"))
		self.assertFalse(research.skipped_title("International Buyer"))
		self.assertFalse(research.skipped_title("Head of International Procurement"))
		self.assertTrue(research.skipped_title("HR Manager"))
		self.assertFalse(research.skipped_title("Head of Shrimp Imports"))

	def test_linkedin_is_stored_in_one_form(self):
		a = self.agent()
		c = self.company(a)
		p = frappe.get_doc({"doctype": "Excom AI Person", "company": c.name, "email": f"h.u@{DOMAIN}", "first_name": "H",
			"linkedin_url": "http://es.linkedin.com/in/H-U-123/", "status": "New"}).insert(ignore_permissions=True)
		self.assertEqual(p.linkedin_url, "https://www.linkedin.com/in/h-u-123")
		self.assertEqual(research.known_person(None, {"linkedin_url": "https://www.linkedin.com/in/h-u-123"}), p.name)

	def test_a_forgotten_person_is_never_found_or_added_again(self):
		a = self.agent()
		c = self.company(a)
		self.run_now(tasks.add(a.name, "find_people", subject=("Excom AI Company", c.name)))
		carlos = self.people(c.name)["Carlos"]
		out = people_finder.forget_person(person=carlos.name, reason="QA PF")
		self.assertEqual(out["forgotten"], 1)
		self.assertFalse(frappe.db.exists("Excom AI Person", carlos.name))
		self.assertTrue(research.forgotten({"provider": "Apollo", "external_id": "ap-1"}))
		frappe.db.set_value("Excom AI Company", c.name, "people_checked_on", None)
		self.run_now(tasks.add(a.name, "find_people", subject=("Excom AI Company", c.name)))
		self.assertNotIn("Carlos", self.people(c.name))
		lead = self.lead()
		found = people_finder.find_people("Lead", lead)
		self.assertNotIn("Apollo:ap-1", [x["pick"] for x in found["candidates"]])

	def test_a_lookup_is_paid_once_for_everyone(self):
		lead = self.lead()
		people_finder.find_people("Lead", lead)
		with patch.object(research, "enrich_one", wraps=research.enrich_one) as enrich, \
				patch.object(pt.Prospeo, "fake_enrich", return_value=None):
			out = people_finder.add_people("Lead", lead, ["Apollo:ap-2"])  # Lucía: no address anywhere
			self.assertEqual([x["full_name"] for x in out["no_email"]], ["Lucía Núñez"])
			frappe.cache.delete_value(people_finder._key("Lead", lead))  # the list expires, or another user searches
			found = people_finder.find_people("Lead", lead)
			lucia = next(x for x in found["candidates"] if x["pick"] == "Apollo:ap-2")
			self.assertEqual((lucia["looked_up"], lucia["has_email"], lucia["known_email"]), (True, False, None))
			self.assertEqual(lucia["linkedin_url"], "https://www.linkedin.com/in/lucia-nunez-qa")
			people_finder.add_people("Lead", lead, ["Apollo:ap-2"])
		self.assertEqual(enrich.call_count, 1)  # nobody pays for "no address" twice

	def test_another_desks_contacts_are_not_shown(self):
		lead = self.lead()
		people_finder.find_people("Lead", lead)
		people_finder.add_people("Lead", lead, ["Apollo:ap-1"])
		frappe.cache.delete_value("excom_ai_people_lookup:Apollo:ap-1")
		with patch.object(people_finder, "_can_see_contact", return_value=False):
			self.assertEqual(people_finder._known({"provider": "Apollo", "external_id": "ap-1"}), (None, None))
		self.assertEqual(people_finder._known({"provider": "Apollo", "external_id": "ap-1"})[0], f"carlos.ramirez@{LEAD_DOMAIN}")

	def test_footer_in_the_buyers_language(self):
		html = mail.footer("ID-1", "", "Apollo.io", language="es")
		self.assertIn("Darse de baja", html)
		self.assertIn("Apollo.io, una base de datos", html)
		self.assertIn("Unsubscribe", mail.footer("ID-1", "", None, language="ja"))  # no words for it yet: English
