"""Ad bill cost centre in Location and Cost Center branch mode. Made-up data, no network.

    bench --site <site> execute excom.excom.tests.run.run --kwargs "{'module': 'excom.excom_ads.tests.test_ads_bill_branch'}"

Business Needed Solutions' branch helper is replaced by a fake, so this runs on
a site without it.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from excom.excom_ads import bills

DEFAULT = "Company Default CC"


class FakeBranchApi:
	def __init__(self, mirrors=None):
		self.mirrors = mirrors or {}

	def is_unallocated(self, cost_center, company):
		return not cost_center or cost_center == DEFAULT

	def get_branch_details(self, cost_center):
		return frappe._dict(mirror=self.mirrors.get(cost_center))


def _line(cc=None):
	return frappe._dict(description="Ad spend", account="acct-1", cost_center=cc)


class TestAdsBillBranch(FrappeTestCase):
	def setUp(self):
		self.doc = frappe._dict(company="Any Company")
		self.api = FakeBranchApi({"Branch A": "Loc A", "Branch B": "Loc B"})

	def _settings(self, value=None):
		return patch.object(bills, "get_settings", return_value=frappe._dict(bill_branch_cost_center=value))

	def test_line_first(self):
		with self._settings("Branch B"):
			got = bills._branch_for_line(self.api, self.doc, _line("Branch A"), frappe._dict(cost_center="Branch B"), frappe._dict())
		self.assertEqual(got, "Branch A")

	def test_line_map_then_bill_map_then_setting(self):
		with self._settings("Branch S"):
			self.assertEqual(
				bills._branch_for_line(self.api, self.doc, _line(), frappe._dict(cost_center="Branch A"), frappe._dict(cost_center="Branch B")),
				"Branch A",
			)
			self.assertEqual(
				bills._branch_for_line(self.api, self.doc, _line(), frappe._dict(), frappe._dict(cost_center="Branch B")),
				"Branch B",
			)
			self.assertEqual(
				bills._branch_for_line(self.api, self.doc, _line(DEFAULT), frappe._dict(cost_center=DEFAULT), frappe._dict()),
				"Branch S",
			)

	def test_no_branch_goes_to_review(self):
		with self._settings(None):
			with self.assertRaises(bills.BillProblem) as ctx:
				bills._branch_for_line(self.api, self.doc, _line(DEFAULT), frappe._dict(), frappe._dict(cost_center=DEFAULT))
		self.assertIn("No branch for bill line", str(ctx.exception))

	def test_header_and_line_locations(self):
		pi = frappe.new_doc("Purchase Invoice")
		pi.append("items", {"cost_center": "Branch A"})
		pi.append("items", {"cost_center": "Branch B"})
		with self._settings("Branch A"):
			bills._set_bill_branch(self.api, pi)
		self.assertEqual(pi.cost_center, "Branch A")
		if pi.meta.has_field("location"):
			self.assertEqual(pi.location, "Loc A")
		if pi.items[0].meta.has_field("location"):
			self.assertEqual([it.location for it in pi.items], ["Loc A", "Loc B"])

	def test_header_from_the_lines_one_branch(self):
		pi = frappe.new_doc("Purchase Invoice")
		pi.append("items", {"cost_center": "Branch B"})
		with self._settings(None):
			bills._set_bill_branch(self.api, pi)
		self.assertEqual(pi.cost_center, "Branch B")

	def test_location_mode_or_no_bns_is_untouched(self):
		with patch("frappe.get_installed_apps", return_value=["frappe", "erpnext", "excom"]):
			self.assertIsNone(bills._branch_api())
