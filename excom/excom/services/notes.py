"""
One notes model. A note — typed in the chat as an internal note or in the Notes tab — is a Frappe
`Comment` on the party's record: the open Lead / Opportunity / Customer when there is one, otherwise the
conversation thread. Desk shows the same comment on the same document. The chat feed and the Notes
tab both read from here, so there is one owner doctype and nothing to keep in sync.

Read side (2026-12-20): salespeople also write in the Notes section of a Lead or Opportunity in Desk
(child table `notes`, doctype CRM Note). Those are read too, and from every record linked to the person,
open or not: a converted Lead's notes are still the history of the customer.
"""

import frappe
from frappe import _
from frappe.utils import escape_html

from excom.excom.services import crm_gateway as gw


def note_target(omni_identity: str, thread: str | None = None) -> tuple[str, str]:
	recs = gw.find_open_records_for_identity(omni_identity) if omni_identity else []
	if recs:
		return recs[0].doctype, recs[0].name
	if thread:
		return "Excom Thread", thread
	latest = frappe.get_all("Excom Thread", filters={"omni_identity": omni_identity}, order_by="last_message_at desc", pluck="name", limit=1)
	if latest:
		return "Excom Thread", latest[0]
	return "Omni Identity", omni_identity


def add_note(omni_identity: str, content: str, thread: str | None = None) -> dict:
	if not content or not content.strip():
		frappe.throw(_("Note content cannot be empty"))
	dt, name = note_target(omni_identity, thread)
	html = content if "<" in content and ">" in content else escape_html(content.strip()).replace("\n", "<br>")
	c = frappe.get_doc({"doctype": "Comment", "comment_type": "Comment", "reference_doctype": dt, "reference_name": name, "content": html, "comment_email": frappe.session.user, "comment_by": frappe.utils.get_fullname(frappe.session.user)})
	c.flags.ignore_permissions = True
	c.insert()
	for t in ([thread] if thread else frappe.get_all("Excom Thread", filters={"omni_identity": omni_identity}, pluck="name", limit=5)):
		frappe.publish_realtime("excom:message_received", {"thread": t, "message": f"cmt:{c.name}", "omni_identity": omni_identity, "direction": "Outbound", "preview": frappe.utils.strip_html(html)[:100], "is_internal": 1}, after_commit=True)
	return _row(c.as_dict(), dt, name)


def _row(c, dt: str, name: str) -> dict:
	return {"name": c.get("name"), "content": c.get("content"), "comment_email": c.get("comment_email") or c.get("owner"), "comment_by": c.get("comment_by") or frappe.utils.get_fullname(c.get("owner")), "owner": c.get("owner"), "creation": str(c.get("creation")), "on_doctype": dt, "on_name": name}


def targets_for_identity(omni_identity: str) -> list[tuple[str, str]]:
	"""Every document a note about this person may sit on: all linked ERP records, threads, the identity."""
	out: list[tuple[str, str]] = []
	for ln in frappe.get_all("Omni Identity Link", filters={"parent": omni_identity, "parenttype": "Omni Identity"}, fields=["linked_doctype", "linked_name"]):
		out.append((ln.linked_doctype, ln.linked_name))
	for t in frappe.get_all("Excom Thread", filters={"omni_identity": omni_identity}, pluck="name"):
		out.append(("Excom Thread", t))
	out.append(("Omni Identity", omni_identity))
	return out


def _notes_field(doctype: str) -> str | None:
	"""The Table field holding CRM Notes on this doctype (Lead, Opportunity, Prospect in ERPNext), if any."""
	if not frappe.db.exists("DocType", "CRM Note"):
		return None
	return next((f.fieldname for f in frappe.get_meta(doctype).get_table_fields() if f.options == "CRM Note"), None)


def desk_notes(dt: str, name: str, since=None, limit: int = 200) -> list[dict]:
	"""Notes typed in the Notes section of the record in Desk, as note rows (oldest first)."""
	field = _notes_field(dt)
	if not field:
		return []
	filters = {"parenttype": dt, "parent": name, "parentfield": field}
	if since:
		filters["added_on"] = [">=", since]
	out = []
	for n in frappe.get_all("CRM Note", filters=filters, fields=["name", "note", "added_by", "added_on", "creation"],
			order_by="added_on asc", limit=limit, ignore_permissions=True):  # fmt: skip
		if not frappe.utils.strip_html(n.note or "").strip():
			continue
		user = n.added_by or "Administrator"
		out.append({"name": f"crmnote:{n.name}", "content": n.note, "comment_email": user,
			"comment_by": frappe.utils.get_fullname(user), "owner": user, "creation": str(n.added_on or n.creation),
			"on_doctype": dt, "on_name": name})
	return out


def _comments(dt: str, name: str, since=None, limit: int = 200) -> list[dict]:
	filters = {"reference_doctype": dt, "reference_name": name, "comment_type": "Comment"}
	if since:
		filters["creation"] = [">=", since]
	return [_row(c, dt, name) for c in frappe.get_all("Comment", filters=filters,
		fields=["name", "content", "comment_email", "comment_by", "owner", "creation"], limit=limit, ignore_permissions=True)]


def party_notes(omni_identity: str, since=None, limit: int = 200) -> list[dict]:
	"""Every note about the person: comments and Desk Notes on every linked record (open or not), the
	threads and the identity. Newest first."""
	rows: list[dict] = []
	for dt, name in targets_for_identity(omni_identity):
		if not frappe.db.exists("DocType", dt) or not frappe.db.exists(dt, name):
			continue
		rows += _comments(dt, name, since, limit) + desk_notes(dt, name, since, limit)
	rows.sort(key=lambda r: r["creation"], reverse=True)
	return rows[:limit]


def list_notes(omni_identity: str, limit: int = 100) -> list[dict]:
	return party_notes(omni_identity, limit=limit)


def feed_notes(thread_id: str, since=None) -> list[dict]:
	"""Notes rendered inside a conversation: everything party_notes finds for its person (or, with no
	person, the thread's own comments), shaped as internal messages."""
	oi = frappe.db.get_value("Excom Thread", thread_id, "omni_identity")
	rows = party_notes(oi, since) if oi else _comments("Excom Thread", thread_id, since)
	return [as_feed_message(r, thread_id) for r in rows]


def as_feed_message(r: dict, thread_id: str | None = None) -> dict:
	key = r["name"] if str(r["name"]).startswith("crmnote:") else f"cmt:{r['name']}"
	return {
		"name": key, "thread": thread_id, "direction": "Outbound", "message_type": "Text",
		"content_text": frappe.utils.strip_html((r.get("content") or "").replace("<br>", "\n").replace("</p>", "</p>\n")).strip(),
		"content_html": r.get("content"), "delivery_status": "Read", "is_internal": 1,
		"created_by_user": r.get("comment_email") or r.get("owner"), "sender_name": r.get("comment_by") or frappe.utils.get_fullname(r.get("owner")),
		"creation": r["creation"], "provider_timestamp": r["creation"], "note_on": {"doctype": r["on_doctype"], "name": r["on_name"]},
		"media_file": None, "reactions": {}, "reply_to": None,
	}


def latest_notes(identities: list[str]) -> dict[str, dict]:
	"""{identity: {text, by, at, on_doctype}}: the newest note about each person, wherever it was written (comments
	on their records, threads or identity; Desk Notes on their leads and opportunities). A few queries for a
	whole Inbox page."""
	ids = [i for i in set(identities or []) if i]
	if not ids:
		return {}
	owner_of: dict[tuple[str, str], str] = {}
	for ln in frappe.get_all("Omni Identity Link", {"parent": ["in", ids], "parenttype": "Omni Identity"},
			["parent", "linked_doctype", "linked_name"], ignore_permissions=True):  # fmt: skip
		owner_of[(ln.linked_doctype, ln.linked_name)] = ln.parent
	for t in frappe.get_all("Excom Thread", {"omni_identity": ["in", ids]}, ["name", "omni_identity"], ignore_permissions=True):
		owner_of[("Excom Thread", t.name)] = t.omni_identity
	for i in ids:
		owner_of[("Omni Identity", i)] = i
	by_type: dict[str, list[str]] = {}
	for dt, name in owner_of:
		by_type.setdefault(dt, []).append(name)

	best: dict[str, dict] = {}

	def offer(identity, at, html, user, dt):
		text = frappe.utils.strip_html((html or "").replace("<br>", " ").replace("</p>", " ")).strip()
		if identity and text and (identity not in best or str(at) > str(best[identity]["at"])):
			best[identity] = {"text": " ".join(text.split())[:160], "by": user, "at": str(at), "on_doctype": dt}

	for dt, names in by_type.items():
		for c in frappe.db.sql("""SELECT reference_name, content, comment_email, owner, creation FROM `tabComment`
				WHERE comment_type = 'Comment' AND reference_doctype = %s AND reference_name IN %s""", (dt, tuple(names)), as_dict=True):
			offer(owner_of.get((dt, c.reference_name)), c.creation, c.content, c.comment_email or c.owner, dt)
		field = _notes_field(dt) if frappe.db.exists("DocType", dt) else None
		if field:
			for n in frappe.db.sql("""SELECT parent, note, added_by, owner, added_on, creation FROM `tabCRM Note`
					WHERE parenttype = %s AND parentfield = %s AND parent IN %s""", (dt, field, tuple(names)), as_dict=True):
				offer(owner_of.get((dt, n.parent)), n.added_on or n.creation, n.note, n.added_by or n.owner, dt)
	for v in best.values():
		v["by"] = frappe.utils.get_fullname(v["by"]) if v["by"] else ""
	return best
