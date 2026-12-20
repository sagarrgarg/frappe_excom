"""Look up again the companies Apollo's company search found nothing for while it was asked by the full legal name.

Apollo keeps only companies whose name contains the text asked for, so "DIMERC PERU SAC" found nothing where the
company is listed as "Dimerc" (research.search_name). Only the searches that came back empty are tried again: a
company Apollo did answer about (a near name, two of a name) or a name too general to look up stays as it was."""

import frappe


def execute():
	if not frappe.db.has_column("Excom AI Company", "website_lookup"):
		return
	frappe.db.sql(
		"""UPDATE `tabExcom AI Company` SET website_lookup = NULL, website_checked_on = NULL
		WHERE website_lookup = 'Not found' AND IFNULL(domain, '') = ''
		AND research_notes LIKE %s""",
		("%Apollo found no clear match (no company of that name)%",),
	)
