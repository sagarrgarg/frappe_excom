import json

import frappe
from frappe import _
from excom.excom.utils.ratelimit import user_rate_limit
from frappe.utils import flt, now_datetime

from excom.excom.services.access import deny
from excom.excom.services.thread_service import send_outbound_message
from excom.excom.utils.errors import ExcomProviderError, ExcomRateLimitError
from excom.excom.services.whatsapp_errors import ExcomConsentError

# Anyone who may open Excom at all. Excom Admin belongs here too: the tier that owns the
# system must be able to use the thing it configures.
EXCOM_ROLES = {"System Manager", "Excom Admin", "Excom Agent"}

MAX_MESSAGE_LENGTH = {
    "whatsapp": 4096,
    "email": 100_000,
    "webchat": 10_000,
}
DEFAULT_MAX_LENGTH = 10_000


def _sanitize_message(text: str, thread_id: str = "") -> str:
    """Strip dangerous HTML and enforce max length per channel."""
    if not text:
        return text

    text = frappe.utils.sanitize_html(text)

    channel = ""
    if thread_id:
        channel = frappe.db.get_value("Excom Thread", thread_id, "channel") or ""

    max_len = MAX_MESSAGE_LENGTH.get(channel, DEFAULT_MAX_LENGTH)
    if len(text) > max_len:
        frappe.throw(
            _("Message exceeds maximum length of {0} characters for {1}").format(
                max_len, channel or "this channel"
            )
        )

    return text


def _check_excom_access() -> None:
    """Block users without any Excom role from accessing chat APIs."""
    if not EXCOM_ROLES.intersection(frappe.get_roles(frappe.session.user)):
        deny(
            _("You do not have access to Excom."),
            needs_roles=("Excom Agent", "Excom Admin"),
        )


# Two roles, and that is the whole model:
#   Excom Agent — work the inbox: answer, note, tag, transfer, claim, promote to a lead
#   Excom Admin — that, plus everything else: teams, members, reassignment, audit, channels, Meta,
#                 tokens, templates, embed, settings
#
# There used to be a third tier, Excom Manager, sitting between them. Two tiers was the ask: a
# person either works conversations or runs the system, and a middle role nobody could describe in
# one sentence only made every check ambiguous.
#
# Visibility is a different axis and does not come from these at all: it comes from the team tree
# (Excom Team Member.role). Being able to add somebody to a desk is not the same as being able to
# read every conversation in the company.
ADMIN_ROLES = {"System Manager", "Excom Admin"}
# Kept as a name because "may run people and desks" reads better at the call sites than
# ADMIN_ROLES; with two roles the two sets are the same thing.
MANAGER_ROLES = ADMIN_ROLES


def _user_can_access_thread(thread_id: str) -> bool:
    """One rule for every entry point: see excom_thread.can_access()."""
    if not thread_id:
        return False
    from excom.excom.doctype.excom_thread.excom_thread import can_access

    return can_access(thread_id, frappe.session.user)


def _check_identity_access(omni_identity: str) -> None:
    """A contact is yours if one of their conversations or records is yours.

    _check_excom_access() only asks "are you an Excom user at all", which let any agent read another
    desk's contact, their activity trail, their linked records — and close or reopen their
    conversations.

    A contact nobody has claimed stays open to everybody, the same way an unclaimed chat does:
    otherwise nobody could ever start the first conversation with a new lead.
    """
    _check_excom_access()
    if not omni_identity:
        frappe.throw(_("No contact given"))
    from excom.excom.doctype.excom_thread.excom_thread import can_access

    threads = frappe.get_all("Excom Thread", filters={"omni_identity": omni_identity}, pluck="name")
    for thread in threads:
        if can_access(thread, frappe.session.user):
            return

    from excom.excom.services import crm_gateway as gw
    from excom.excom.services.crm_visibility import can_read

    records = gw.find_open_records_for_identity(omni_identity)
    for r in records:
        if can_read(frappe.get_doc(r.doctype, r.name), frappe.session.user):
            return

    if not threads and not records:
        return  # nobody owns this contact yet

    deny(
        _("You do not have access to this contact."),
        detail=_("Their conversations and records belong to another desk. A manager can transfer one to you."),
    )


def _check_thread_access(thread_id: str) -> None:
    """Throw PermissionError unless the current user may see this thread (S4)."""
    _check_excom_access()
    if not _user_can_access_thread(thread_id):
        deny(_("You do not have access to this conversation."), detail=_thread_ownership_detail(thread_id))


def _thread_ownership_detail(thread_id: str) -> str:
    """Say who does hold the conversation, so the refusal names the person to ask."""
    row = frappe.db.get_value("Excom Thread", thread_id, ["assigned_to", "assigned_team"], as_dict=True)
    if not row:
        return _("Conversation {0} does not exist.").format(thread_id)
    if row.assigned_to:
        return _("It is assigned to {0}{1}. Ask them or an Excom Admin to transfer it.").format(
            row.assigned_to, _(" on the {0} desk").format(row.assigned_team) if row.assigned_team else ""
        )
    if row.assigned_team:
        return _("It sits on the {0} desk and you are not a member of that team.").format(row.assigned_team)
    return _("It is unclaimed, and you are not in the shared inbox team.")


def _is_manager() -> bool:
	"""Running people and desks, which here means seeing every conversation on the site."""
	return bool(set(frappe.get_roles(frappe.session.user)) & MANAGER_ROLES)


def visible_threads_clause(params: dict, alias: str = "t") -> str:
	"""SQL for "conversations this person may see", or "" when they may see them all.

	The same rule as opening one (excom_thread.can_access) and as the Desk list: this used to be a
	second copy that read teams and unowned chats differently, which is how a badge comes to promise
	something the list then refuses to show. `params` is kept for callers; values are inlined.
	"""
	from excom.excom.doctype.excom_thread.excom_thread import visibility_sql

	return visibility_sql(frappe.session.user, alias)


def _check_send_access(thread_id: str) -> None:
	"""Replying needs the number or mailbox, not only the conversation (excom_thread.can_send_from)."""
	from excom.excom.doctype.excom_thread.excom_thread import can_send_from

	if not can_send_from(thread_id, frappe.session.user):
		account = frappe.db.get_value("Excom Thread", thread_id, "account")
		deny(
			_("You cannot reply from {0}.").format(account or _("this account")),
			detail=_("Your teams are not allowed on that number or mailbox. Reply from one of your own, or ask an Excom Admin to add your team to it."),
		)


def _check_manager_access() -> None:
    """Running people and desks: teams, members, roles, reassignment, the audit log."""
    if not MANAGER_ROLES.intersection(frappe.get_roles(frappe.session.user)):
        deny(_("This is a manager action."), needs_roles=sorted(MANAGER_ROLES))


def _check_admin_access() -> None:
    """Running the system: channels, credentials, connections, templates, settings.

    Separate from _check_manager_access on purpose. A sales head who needs to add somebody to their
    own desk should not thereby hold the WhatsApp access tokens, the Meta Business connection and
    the power to regenerate webhook secrets.
    """
    if not ADMIN_ROLES.intersection(frappe.get_roles(frappe.session.user)):
        deny(
            _("This is an administrator action: channels, credentials, connections, templates and settings."),
            needs_roles=sorted(ADMIN_ROLES),
        )


@frappe.whitelist()
@user_rate_limit(limit=600, seconds=60)  # list polling + several tabs must never trip this; abuse guard only
def get_threads(
    search: str = "",
    limit: int = 50,
    offset: int = 0,
    team: str = "",
    broadcast: str = "",
    broadcast_status: str = "",
    channel: str = "",
    account: str = "",
    date_from: str = "",
    date_to: str = "",
    archived: int = 0,
    lane: str = "",
    folder: str = "",
    lead_owner: str = "",
):
    """
    Inbox query: returns threads ordered by last_message_at.
    lead_owner: only people whose Lead this user owns ("__none__": a Lead with no owner). The owner of
    the lead, not who the chat is assigned to: a manager's "whose leads".
    folder: a mail folder (drafts, scheduled, sent, archive, spam, trash; see
    channels/email/mailbox.folder_where). Blank or "inbox" is the inbox. Sent is ordered by our
    last message; Drafts rows carry the draft's subject as their preview.
    archived=1 returns Closed (archived) threads instead of open ones.
    lane="focused" leaves out Other (newsletters, notifications, automated mail); lane="other" is
    only those; blank is both (search, deep links). See services/inbox_lane.py.
    Enriches each thread with contact data from Omni Identity and User.

    Channel/account filtering:
    - channel="whatsapp": only WhatsApp threads
    - account="ACC-00001": only threads on this specific Excom Channel Account

    Date range filtering:
    - date_from="2026-03-01": threads with last_message_at >= this date
    - date_to="2026-03-29": threads with last_message_at <= end of this date

    Team filtering:
    - team="" (default): threads in user's teams + General (unassigned) + directly assigned
    - team="__general__": only unassigned threads (assigned_team IS NULL)
    - team="<team_name>": only threads assigned to that team

    Broadcast filtering:
    - broadcast="EXBC-00001": only threads whose omni_identity received this broadcast
    - broadcast_status="Sent": further filter by delivery status in the broadcast log
    """
    _check_excom_access()
    limit = int(limit)
    offset = int(offset)

    from excom.excom.channels.email import mailbox

    if folder and folder not in mailbox.MAIL_FOLDERS:
        frappe.throw(_("Unknown folder {0}").format(folder))
    in_folder = mailbox.folder_where(folder, "t")
    if in_folder:
        conditions = in_folder
        lane = ""  # Focused / Other is the inbox's split only
    else:
        conditions = "t.status = 'Closed'" if int(archived or 0) else "t.status NOT IN ('Closed', 'Spam')"
    params: dict = {"limit": limit, "offset": offset, "current_user": frappe.session.user}

    if search:
        conditions += " AND (t.display_name LIKE %(search)s OR t.primary_phone LIKE %(search)s)"
        params["search"] = f"%{search}%"

    if channel:
        conditions += " AND t.channel = %(channel_filter)s"
        params["channel_filter"] = channel

    if account:
        conditions += " AND t.account = %(account_filter)s"
        params["account_filter"] = account

    if date_from:
        conditions += " AND t.last_message_at >= %(date_from)s"
        params["date_from"] = date_from

    if date_to:
        conditions += " AND t.last_message_at <= %(date_to)s"
        params["date_to"] = f"{date_to} 23:59:59"

    if broadcast:
        bl_filter = ""
        if broadcast_status:
            bl_filter = " AND bl.status = %(broadcast_status)s"
            params["broadcast_status"] = broadcast_status
        conditions += (
            " AND t.omni_identity IN ("
            "   SELECT bl.omni_identity FROM `tabExcom Broadcast Log` bl"
            f"   WHERE bl.broadcast = %(broadcast)s{bl_filter}"
            " )"
        )
        params["broadcast"] = broadcast

    if lead_owner:
        owned = "IFNULL(ld.lead_owner, '') = ''" if lead_owner == "__none__" else "ld.lead_owner = %(lead_owner)s"
        conditions += (
            " AND t.omni_identity IN ("
            "   SELECT ol.parent FROM `tabOmni Identity Link` ol JOIN `tabLead` ld ON ld.name = ol.linked_name"
            f"   WHERE ol.linked_doctype = 'Lead' AND {owned}"
            " )"
        )
        params["lead_owner"] = lead_owner

    from excom.excom.services import inbox_lane

    if lane == "focused":
        conditions += " AND " + inbox_lane.focused_clause("t")
    elif lane == "other":
        conditions += " AND " + inbox_lane.other_clause("t")

    is_manager = _is_manager()

    if team == "__general__":
        if not is_manager:
            from excom.excom.doctype.excom_team.excom_team import get_user_teams
            if "General" not in get_user_teams():
                frappe.throw(_("You do not have access to the General inbox"), frappe.PermissionError)
        conditions += " AND t.assigned_team IS NULL"
    elif team:
        if not is_manager:
            from excom.excom.doctype.excom_team.excom_team import get_user_teams
            if team not in get_user_teams():
                frappe.throw(_("You are not a member of {0}").format(team), frappe.PermissionError)
        conditions += " AND t.assigned_team = %(team_filter)s"
        params["team_filter"] = team
    else:
        clause = visible_threads_clause(params, alias="t")
        if clause:
            conditions += " AND " + clause

    broadcast_badge_join = ""
    broadcast_badge_col = ""
    if broadcast:
        broadcast_badge_join = (
            " LEFT JOIN `tabExcom Broadcast Log` bl_badge"
            " ON bl_badge.omni_identity = t.omni_identity AND bl_badge.broadcast = %(broadcast)s"
        )
        broadcast_badge_col = ", bl_badge.status AS broadcast_delivery_status"

    threads = frappe.db.sql(
        f"""
        SELECT t.name, t.display_name, t.primary_phone, t.last_message_at,
               t.last_message_preview, t.last_message_direction, t.unread_count,
               t.status, t.assigned_to, t.assigned_team, t.omni_identity,
               t.channel, t.account, t.inbox_lane,
               oi.primary_email,
               u.full_name AS assigned_to_name, u.user_image AS assigned_to_avatar,
               COALESCE(u.enabled, 0) AS assigned_to_enabled,
               t.closure_outcome, t.closure_reason, t.closed_by, t.closed_at,
               et.team_name AS assigned_team_name,
               t.ai_agent, t.ai_mode, t.ai_intent, t.ai_stage
               {broadcast_badge_col}
        FROM `tabExcom Thread` t
        LEFT JOIN `tabOmni Identity` oi ON oi.name = t.omni_identity
        LEFT JOIN `tabUser` u ON u.name = t.assigned_to
        LEFT JOIN `tabExcom Team` et ON et.name = t.assigned_team
        {broadcast_badge_join}
        WHERE {conditions}
        ORDER BY {"t.last_outbound_at DESC, t.last_message_at DESC" if folder == "sent" else "t.last_message_at DESC"}
        LIMIT %(limit)s OFFSET %(offset)s
        """,
        params,
        as_dict=True,
    )
    if folder == "drafts" and threads:
        for d in frappe.get_all(
            "Excom Email Draft", filters={"thread": ["in", [t.name for t in threads]]},
            fields=["thread", "subject", "snippet", "modified"], order_by="modified asc",
        ):
            for t in threads:
                if t.name == d.thread:
                    t["last_message_preview"] = ("Draft: " + (d.subject or d.snippet or ""))[:120]
                    t["last_message_at"] = d.modified

    if threads:
        _enrich_company(threads)
        _enrich_tags(threads)
        _enrich_kinds(threads)
        # The latest note about each person (Desk Notes included): the row says it, not a separate Leads page.
        from excom.excom.services.notes import latest_notes
        notes = latest_notes([t.get("omni_identity") for t in threads])
        for t in threads:
            t["latest_note"] = notes.get(t.get("omni_identity"))
        # Whether this person may reply from the conversation's number or mailbox; the composer
        # says so up front instead of failing on send (excom_thread.can_send_from).
        from excom.excom.doctype.excom_thread.excom_thread import can_send_from
        for t in threads:
            t["can_send"] = 1 if can_send_from(t, frappe.session.user) else 0

    return threads


def _enrich_kinds(threads: list):
    """What is this contact? Linked ERP records per identity, one query (Customer/Supplier/Lead/Opportunity/Employee).
    Leads and Opportunities carry their customer_type so the row can say 'Lead · Export Importer'."""
    ids = list({t.omni_identity for t in threads if t.get("omni_identity")})
    for t in threads:
        t["kinds"] = []
    if not ids:
        return
    from excom.excom.services.crm_gateway import kinds_for_identities
    by = kinds_for_identities(ids)
    for t in threads:
        t["kinds"] = by.get(t.get("omni_identity"), [])


def _claim_on_talk(thread_id: str, user: str | None = None) -> None:
    """Whoever sends the first message on an unassigned chat (or one whose assignee is disabled)
    gets the chat — and the linked open Lead, if it has no active owner."""
    user = user or frappe.session.user
    if not user or user == "Guest":
        return
    # An AI agent claims for its owner (HLD-007 §11.6): the chat and the lead go to the person in
    # charge and their desk, and the thread remembers which agent handles it.
    from excom.excom_ai.service_user import claim_for
    user = claim_for(user, thread_id)
    row = frappe.db.get_value("Excom Thread", thread_id, ["assigned_to", "assigned_team", "omni_identity"], as_dict=True)
    if not row:
        return
    assignee_active = bool(row.assigned_to) and bool(frappe.db.get_value("User", row.assigned_to, "enabled"))
    if not assignee_active:
        from excom.excom.services.crm_visibility import team_for_user

        update = {"assigned_to": user}
        team = team_for_user(user)
        if team and not row.assigned_team:
            update["assigned_team"] = team
        frappe.db.set_value("Excom Thread", thread_id, update, update_modified=False)
        frappe.publish_realtime("excom:thread_updated", {"thread": thread_id, "event": "assigned"}, after_commit=True)
    if row.omni_identity:
        try:
            from excom.excom.services.crm_flow import claim_lead_for_identity
            claim_lead_for_identity(row.omni_identity, user)
        except Exception:
            frappe.log_error(title="Excom: lead claim on talk failed", message=frappe.get_traceback())


@frappe.whitelist()
def get_recent_broadcasts_for_filter(limit: int = 20) -> list:
    """Return recent submitted broadcasts for the inbox filter dropdown."""
    _check_excom_access()
    return frappe.db.sql(
        """
        SELECT b.name, b.broadcast_name, b.channel, b.status,
               b.total_recipients, b.sent_count, b.failed_count,
               b.creation
        FROM `tabExcom Broadcast` b
        WHERE b.docstatus = 1
        ORDER BY b.creation DESC
        LIMIT %(limit)s
        """,
        {"limit": int(limit)},
        as_dict=True,
    )


def _enrich_company(threads: list):
    """
    Batch-fetch company from linked Contact/Lead for each unique omni_identity.
    Avoids N+1 by fetching all at once.
    """
    identity_names = list({t.omni_identity for t in threads if t.get("omni_identity")})
    if not identity_names:
        return

    links = frappe.db.sql(
        """
        SELECT parent, linked_doctype, linked_name
        FROM `tabOmni Identity Link`
        WHERE parent IN %(ids)s AND linked_doctype IN ('Contact', 'Lead', 'Customer')
        ORDER BY parent, creation ASC
        """,
        {"ids": identity_names},
        as_dict=True,
    )

    identity_company = {}
    for link in links:
        if link.parent in identity_company:
            continue
        company = None
        if link.linked_doctype == "Customer":
            company = frappe.db.get_value("Customer", link.linked_name, "customer_name")
        elif link.linked_doctype == "Lead":
            company = frappe.db.get_value("Lead", link.linked_name, "company_name")
        elif link.linked_doctype == "Contact":
            company = frappe.db.get_value("Contact", link.linked_name, "company_name")
        if company:
            identity_company[link.parent] = company

    for t in threads:
        t["company"] = identity_company.get(t.get("omni_identity"), "")


def _enrich_tags(threads: list):
    """Batch-fetch tags for all threads in one query."""
    thread_names = [t.name for t in threads]
    if not thread_names:
        return

    tag_rows = frappe.db.sql(
        """
        SELECT tt.parent, tt.tag, t.color, t.tag_name
        FROM `tabExcom Thread Tag` tt
        JOIN `tabExcom Tag` t ON t.name = tt.tag
        WHERE tt.parent IN %(names)s
        ORDER BY tt.added_on ASC
        """,
        {"names": thread_names},
        as_dict=True,
    )

    thread_tags: dict = {}
    for row in tag_rows:
        thread_tags.setdefault(row.parent, []).append({
            "tag": row.tag,
            "tag_name": row.tag_name,
            "color": row.color,
        })

    for t in threads:
        t["tags"] = thread_tags.get(t.name, [])


@frappe.whitelist()
@user_rate_limit(limit=300, seconds=60)
def get_messages(thread_id: str, limit: int = 50, before: str = ""):
    """Load messages for a thread, ordered chronologically."""
    _check_thread_access(thread_id)
    limit = int(limit)
    params = {"thread": thread_id, "limit": limit}

    conditions = "m.thread = %(thread)s"
    if before:
        # `before` = COALESCE(provider_timestamp, creation) of the oldest loaded message — same key as ORDER BY
        conditions += " AND COALESCE(m.provider_timestamp, m.creation) < %(before)s"
        params["before"] = before

    messages = frappe.db.sql(
        f"""
        SELECT m.name, m.direction, m.message_type, m.content_text,
               m.media_file, m.delivery_status, m.creation,
               m.provider_timestamp,
               m.provider_message_id, m.reply_to,
               m.created_by_user, m.is_internal, m.scheduled_at,
               m.is_pinned, m.pinned_by, m.reactions,
               m.failure_reason, m.mail_folder, m.mail_seen, m.mail_flagged,
               -- content_json is dropped for most types because it can be large and the feed
               -- never reads it. Email carries its Gmail pointers here; Call carries the id of the
               -- Excom Call row, without which the timeline cannot render a call as anything more
               -- than its one-line preview.
               CASE WHEN m.message_type IN ('Email', 'Call') THEN m.content_json ELSE NULL END AS content_json,
               u.full_name AS sender_name,
               rt.content_text AS reply_to_content,
               rt.direction AS reply_to_direction,
               ru.full_name AS reply_to_sender
        FROM `tabExcom Message` m
        LEFT JOIN `tabUser` u ON u.name = m.created_by_user
        LEFT JOIN `tabExcom Message` rt ON rt.name = m.reply_to
        LEFT JOIN `tabUser` ru ON ru.name = rt.created_by_user
        WHERE {conditions}
        ORDER BY COALESCE(m.provider_timestamp, m.creation) DESC, m.creation DESC
        LIMIT %(limit)s
        """,
        params,
        as_dict=True,
    )
    # Newest page first from SQL (so long threads show their latest messages), returned oldest→newest.
    messages.reverse()
    has_more = len(messages) >= limit

    for msg in messages:
        if msg.reactions and isinstance(msg.reactions, str):
            try:
                msg.reactions = json.loads(msg.reactions)
            except (json.JSONDecodeError, TypeError):
                msg.reactions = {}

    # Opening a chat never claims it (claim happens on the first outbound message — see _claim_on_talk).
    auto_claimed_by = None

    # Internal notes are Comments (one model with the Notes tab); show them inline, newest page only.
    if not before:
        from excom.excom.services.notes import feed_notes
        oldest = min((str(m.get("provider_timestamp") or m.get("creation")) for m in messages), default=None) if has_more else None
        notes = feed_notes(thread_id, since=oldest)
        if notes:
            messages = sorted(messages + notes, key=lambda m: str(m.get("provider_timestamp") or m.get("creation")))

    return {"messages": messages, "auto_claimed_by": auto_claimed_by, "has_more": has_more}


@frappe.whitelist()
@user_rate_limit(limit=30, seconds=60)
def send_message(thread_id: str, message: str = "", message_type: str = "Text",
                 media_url: str = "", reply_to: str = "", sticker_name: str = ""):
    """
    Send a message on an existing thread.

    Args:
        thread_id: Excom Thread name
        message: Text content (required for Text, optional caption for media)
        message_type: Text | Image | Video | Audio | Document | Sticker
        media_url: Frappe file URL for media messages
        reply_to: Excom Message name being replied to
        sticker_name: Excom Sticker name (for Sticker type)
    """
    _check_thread_access(thread_id)
    _check_send_access(thread_id)
    _claim_on_talk(thread_id)
    message = _sanitize_message(message, thread_id)

    if message_type == "Sticker" and sticker_name:
        sticker = frappe.get_doc("Excom Sticker", sticker_name)
        if not sticker.media_id and not sticker.sticker_file:
            frappe.throw(_("This sticker has no media. Please re-upload it."))
        media_url = media_url or sticker.sticker_file or ""

    try:
        msg_name = send_outbound_message(
            thread_name=thread_id,
            content_text=message,
            message_type=message_type,
            media_file=media_url,
            sticker_name=sticker_name,
            reply_to=reply_to,
        )
        frappe.db.commit()
        return {"success": True, "message_name": msg_name}
    except Exception as e:
        frappe.log_error(
            title="Excom send_message failed",
            message=f"thread_id={thread_id}\n{str(e)}",
        )
        raise


@frappe.whitelist()
def get_stickers(pack: str = ""):
    """
    Fetch available stickers, optionally filtered by pack.

    Args:
        pack: Filter by sticker pack name

    Returns:
        list of sticker dicts with name, sticker_name, pack, sticker_file,
        media_id, is_animated
    """
    _check_excom_access()
    filters = {"enabled": 1}
    if pack:
        filters["pack"] = pack

    stickers = frappe.get_all(
        "Excom Sticker",
        filters=filters,
        fields=["name", "sticker_name", "pack", "sticker_file", "media_id", "is_animated"],
        order_by="pack asc, sticker_name asc",
    )
    packs = frappe.get_all(
        "Excom Sticker",
        filters={"enabled": 1},
        fields=["pack"],
        group_by="pack",
        order_by="pack asc",
    )
    return {
        "stickers": stickers,
        "packs": [p["pack"] for p in packs],
    }


@frappe.whitelist()
def mark_read(thread_id: str):
    """Reset unread count for a thread."""
    _check_thread_access(thread_id)
    frappe.db.set_value("Excom Thread", thread_id, "unread_count", 0)
    from excom.excom.channels.email import mailbox
    mailbox.set_thread_seen(thread_id, True)  # and read in the mailbox (email only)
    return {"success": True}


@frappe.whitelist()
def mark_unread(thread_id: str):
    """Mark a thread as unread by setting unread_count to 1 if currently zero."""
    _check_thread_access(thread_id)
    current = frappe.db.get_value("Excom Thread", thread_id, "unread_count") or 0
    if current == 0:
        frappe.db.set_value("Excom Thread", thread_id, "unread_count", 1)
    from excom.excom.channels.email import mailbox
    mailbox.set_thread_seen(thread_id, False)
    return {"success": True}


@frappe.whitelist()
def get_linked_entities(omni_identity: str):
    """
    Fetch all linked ERP entities from the Omni Identity's linked_entities child table.
    Returns list of {linked_doctype, linked_name, role, title} for display in the sidebar.
    """
    _check_identity_access(omni_identity)
    if not omni_identity or not frappe.db.exists("Omni Identity", omni_identity):
        return []

    links = frappe.get_all(
        "Omni Identity Link",
        filters={"parent": omni_identity},
        fields=["linked_doctype", "linked_name", "role"],
        order_by="creation desc",
    )

    result = []
    for link in links:
        title = link.linked_name
        try:
            doc = frappe.get_cached_doc(link.linked_doctype, link.linked_name)
            title = (
                getattr(doc, "customer_name", None)
                or getattr(doc, "lead_name", None)
                or getattr(doc, "company_name", None)
                or getattr(doc, "supplier_name", None)
                or (
                    (getattr(doc, "first_name", None) or "")
                    + " "
                    + (getattr(doc, "last_name", None) or "")
                ).strip()
                or getattr(doc, "email_id", None)
            )
        except Exception:
            pass
        result.append(
            {
                "linked_doctype": link.linked_doctype,
                "linked_name": link.linked_name,
                "role": link.role or "Unknown",
                "title": str(title).strip() if title else link.linked_name,
            }
        )
    return result


@frappe.whitelist()
def get_conversation_stats(omni_identity: str):
    """
    Returns real conversation statistics across ALL threads for an Omni Identity:
    - total_messages: total Excom Message count
    - inbound_count / outbound_count: breakdown by direction
    - erp_users_replied: whether any ERP user has sent an outbound message
    - avg_response_time_seconds: average seconds between an inbound message
      and the next outbound reply (calculated per-thread, then averaged)
    - channels: list of distinct channels used
    """
    _check_identity_access(omni_identity)
    empty = {
        "total_messages": 0,
        "inbound_count": 0,
        "outbound_count": 0,
        "erp_users_replied": False,
        "avg_response_time_seconds": None,
        "channels": [],
    }

    if not omni_identity:
        return empty

    thread_names = frappe.get_all(
        "Excom Thread",
        filters={"omni_identity": omni_identity},
        pluck="name",
    )

    if not thread_names:
        return empty

    channels = list(set(
        frappe.get_all(
            "Excom Thread",
            filters={"name": ["in", thread_names]},
            pluck="channel",
        )
    ))

    messages = frappe.db.sql(
        """
        SELECT direction, creation, thread
        FROM `tabExcom Message`
        WHERE thread IN %(threads)s
        ORDER BY thread, creation ASC
        """,
        {"threads": thread_names},
        as_dict=True,
    )

    total = len(messages)
    inbound = sum(1 for m in messages if m.direction == "Inbound")
    outbound = sum(1 for m in messages if m.direction == "Outbound")
    erp_replied = outbound > 0

    response_times = []
    last_inbound_at = None
    current_thread = None
    for m in messages:
        if m.thread != current_thread:
            current_thread = m.thread
            last_inbound_at = None
        if m.direction == "Inbound":
            last_inbound_at = m.creation
        elif m.direction == "Outbound" and last_inbound_at is not None:
            delta = (m.creation - last_inbound_at).total_seconds()
            response_times.append(delta)
            last_inbound_at = None

    avg_response = None
    if response_times:
        avg_response = flt(sum(response_times) / len(response_times), 0)

    return {
        "total_messages": total,
        "inbound_count": inbound,
        "outbound_count": outbound,
        "erp_users_replied": erp_replied,
        "avg_response_time_seconds": avg_response,
        "channels": channels,
    }


@frappe.whitelist()
def get_ai_suggestions(thread_id: str, force_refresh: bool = False):
    """
    Returns AI suggestions for a thread.
    Phase 2 stub: computes basic insights from message history.
    Full LLM integration deferred to Phase 5.
    """
    _check_thread_access(thread_id)  # it summarises the conversation, so it is the conversation
    if not thread_id or not frappe.db.exists("Excom Thread", thread_id):
        return _empty_ai_response()

    thread = frappe.db.get_value(
        "Excom Thread", thread_id,
        ["omni_identity", "last_message_at", "display_name"],
        as_dict=True,
    )

    messages = frappe.db.sql(
        """
        SELECT direction, creation, content_text
        FROM `tabExcom Message`
        WHERE thread = %(thread)s
        ORDER BY creation DESC
        LIMIT 50
        """,
        {"thread": thread_id},
        as_dict=True,
    )

    total = len(messages)
    inbound = [m for m in messages if m.direction == "Inbound"]
    outbound = [m for m in messages if m.direction == "Outbound"]

    suggested_replies = []
    if outbound:
        seen = set()
        for m in outbound[:10]:
            text = (m.content_text or "").strip()
            if text and len(text) > 10 and text not in seen:
                seen.add(text)
                suggested_replies.append({"text": text, "confidence": 0.7})
            if len(suggested_replies) >= 3:
                break

    summary_text = f"{total} messages exchanged"
    if thread.last_message_at:
        summary_text += f". Last activity: {thread.last_message_at}"

    response_times = []
    sorted_msgs = sorted(messages, key=lambda m: m.creation)
    last_inbound_at = None
    for m in sorted_msgs:
        if m.direction == "Inbound":
            last_inbound_at = m.creation
        elif m.direction == "Outbound" and last_inbound_at:
            response_times.append((m.creation - last_inbound_at).total_seconds())
            last_inbound_at = None

    avg_rt = sum(response_times) / len(response_times) if response_times else None
    best_time = "Unknown"
    if inbound:
        hours = [m.creation.hour for m in inbound]
        from collections import Counter
        most_common_hour = Counter(hours).most_common(1)[0][0]
        best_time = f"{most_common_hour}:00 - {most_common_hour + 1}:00"

    next_actions = _get_next_actions(thread.omni_identity)

    return {
        "suggested_replies": suggested_replies,
        "summary": {
            "text": summary_text,
            "updated_at": str(now_datetime()),
            "sentiment": "neutral",
        },
        "next_actions": next_actions,
        "insights": {
            "response_pattern": f"~{int(avg_rt / 60)}m avg reply time" if avg_rt else "Not enough data",
            "engagement_rate": round(len(outbound) / max(len(inbound), 1), 2) if inbound else 0,
            "best_contact_time": best_time,
        },
    }


def _empty_ai_response():
    return {
        "suggested_replies": [],
        "summary": {"text": "No data available", "updated_at": "", "sentiment": "neutral"},
        "next_actions": [],
        "insights": {"response_pattern": "—", "engagement_rate": 0, "best_contact_time": "—"},
    }


def _get_next_actions(omni_identity: str):
    """Derive next actions from linked ERP entity statuses."""
    actions = []
    if not omni_identity:
        return actions

    links = frappe.get_all(
        "Omni Identity Link",
        filters={"parent": omni_identity},
        fields=["linked_doctype", "linked_name"],
        limit=5,
    )

    for link in links:
        dt, dn = link.linked_doctype, link.linked_name
        if dt == "Lead":
            status = frappe.db.get_value("Lead", dn, "status")
            if status in ("Lead", "Open"):
                actions.append({"action": f"Follow up on Lead {dn}", "priority": "high", "due": ""})
        elif dt == "Customer":
            actions.append({"action": f"Review Customer {dn} account", "priority": "low", "due": ""})

    return actions[:3]


@frappe.whitelist()
def assign_thread(thread_id: str, user: str = ""):
    """
    Assign a thread to the current user or a specified user.
    Used by the "Take Over" button.
    """
    _check_thread_access(thread_id)
    if not user:
        user = frappe.session.user

    frappe.db.set_value("Excom Thread", thread_id, "assigned_to", user)
    frappe.publish_realtime(
        "excom:thread_updated",
        {"thread": thread_id, "event": "assigned"},
        after_commit=True,
    )
    return {"success": True, "assigned_to": user}


@frappe.whitelist()
def transfer_thread(thread_id: str, target_team: str, target_user: str = "", note: str = "") -> dict:
    """Transfer a thread to another team and optionally a specific member.

    When target_user is provided the thread is assigned directly to that
    user within the target team.  Otherwise, assigned_to is cleared so
    any member of the target team can pick it up.
    """
    _check_thread_access(thread_id)
    thread = frappe.db.get_value(
        "Excom Thread", thread_id, ["assigned_team", "display_name"], as_dict=True
    )
    if not thread:
        frappe.throw(_("Thread not found"))
    if not frappe.db.exists("Excom Team", target_team):
        frappe.throw(_("No such team: {0}").format(target_team))

    from_team = thread.assigned_team or ""

    frappe.db.set_value(
        "Excom Thread",
        thread_id,
        {"assigned_team": target_team, "assigned_to": target_user or ""},
    )

    # The contact moves as a whole. A conversation transferred on its own leaves the lead behind,
    # and then neither desk can see both halves of the same customer.
    moved = {}
    identity = frappe.db.get_value("Excom Thread", thread_id, "omni_identity")
    if identity:
        from excom.excom.services.crm_visibility import move_party_to_team

        moved = move_party_to_team(identity, target_team, reason=note or "transferred")

    frappe.get_doc({
        "doctype": "Excom Thread Transfer Log",
        "thread": thread_id,
        "from_team": from_team,
        "to_team": target_team,
        "transferred_by": frappe.session.user,
        "note": note[:500] if note else "",
        "transferred_at": now_datetime(),
    }).insert()  # agents may write the transfer log; nobody may edit or delete it

    frappe.publish_realtime(
        "excom:thread_transferred",
        {
            "thread": thread_id,
            "from_team": from_team,
            "to_team": target_team,
            "target_user": target_user,
            "transferred_by": frappe.session.user,
        },
        after_commit=True,
    )

    frappe.db.commit()
    return {"success": True, "from_team": from_team, "to_team": target_team,
            "assigned_to": target_user, "moved_with_it": moved}


@frappe.whitelist()
def claim_thread(thread_id: str, team: str = "") -> dict:
    """
    Claim a thread from the General inbox.

    Sets assigned_team to the provided team (or user's first team)
    and assigned_to to the current user.
    """
    _check_thread_access(thread_id)
    if not team:
        from excom.excom.services.crm_visibility import team_for_user

        team = team_for_user(frappe.session.user)
        if not team:
            frappe.throw(_("You are not a member of any team"))
    else:
        from excom.excom.doctype.excom_team.excom_team import get_user_teams
        user_teams = get_user_teams()
        if team not in user_teams:
            frappe.throw(_("You are not a member of team {0}").format(team))

    frappe.db.set_value(
        "Excom Thread",
        thread_id,
        {"assigned_team": team, "assigned_to": frappe.session.user},
    )

    frappe.publish_realtime(
        "excom:thread_updated",
        {"thread": thread_id, "event": "claimed", "team": team},
        after_commit=True,
    )

    return {"success": True, "team": team, "assigned_to": frappe.session.user}


@frappe.whitelist()
def get_transfer_history(thread_id: str) -> list:
    """Return the transfer log for a thread."""
    _check_thread_access(thread_id)
    return frappe.db.sql(
        """
        SELECT tl.from_team, tl.to_team, tl.transferred_by, tl.note,
               tl.transferred_at,
               ft.team_name AS from_team_name,
               tt.team_name AS to_team_name,
               u.full_name AS transferred_by_name
        FROM `tabExcom Thread Transfer Log` tl
        LEFT JOIN `tabExcom Team` ft ON ft.name = tl.from_team
        LEFT JOIN `tabExcom Team` tt ON tt.name = tl.to_team
        LEFT JOIN `tabUser` u ON u.name = tl.transferred_by
        WHERE tl.thread = %(thread)s
        ORDER BY tl.transferred_at DESC
        """,
        {"thread": thread_id},
        as_dict=True,
    )


@frappe.whitelist()
def get_response_metrics(omni_identity: str):
    """
    Calculates average response time for an Omni Identity.
    Time between last inbound and next outbound per thread.
    """
    _check_identity_access(omni_identity)
    if not omni_identity:
        return {"avg_response_time_seconds": None}

    thread_names = frappe.get_all(
        "Excom Thread",
        filters={"omni_identity": omni_identity},
        pluck="name",
    )
    if not thread_names:
        return {"avg_response_time_seconds": None}

    messages = frappe.db.sql(
        """
        SELECT direction, creation, thread
        FROM `tabExcom Message`
        WHERE thread IN %(threads)s
        ORDER BY thread, creation ASC
        """,
        {"threads": thread_names},
        as_dict=True,
    )

    response_times = []
    last_inbound_at = None
    current_thread = None
    for m in messages:
        if m.thread != current_thread:
            current_thread = m.thread
            last_inbound_at = None
        if m.direction == "Inbound":
            last_inbound_at = m.creation
        elif m.direction == "Outbound" and last_inbound_at:
            response_times.append((m.creation - last_inbound_at).total_seconds())
            last_inbound_at = None

    avg = flt(sum(response_times) / len(response_times), 0) if response_times else None
    return {"avg_response_time_seconds": avg}


@frappe.whitelist()
def get_canned_responses(search: str = "", channel: str = ""):
    """
    Returns canned responses filtered by search text and channel.
    Includes global responses and current user's personal ones.
    """
    _check_excom_access()
    filters = [
        ["is_global", "=", 1],
    ]

    user_filters = [
        ["is_global", "=", 0],
        ["owner", "=", frappe.session.user],
    ]

    fields = ["name", "title", "shortcode", "content", "category", "channel"]

    global_responses = frappe.get_all(
        "Excom Canned Response",
        filters=filters,
        fields=fields,
        order_by="title asc",
        limit=50,
    )

    personal_responses = frappe.get_all(
        "Excom Canned Response",
        filters=user_filters,
        fields=fields,
        order_by="title asc",
        limit=50,
    )

    all_responses = global_responses + personal_responses

    if channel and channel != "All":
        all_responses = [
            r for r in all_responses
            if r.channel in ("All", channel)
        ]

    if search:
        q = search.lower()
        all_responses = [
            r for r in all_responses
            if q in (r.title or "").lower()
            or q in (r.shortcode or "").lower()
            or q in (r.content or "").lower()
        ]

    return all_responses


@frappe.whitelist()
@user_rate_limit(limit=30, seconds=60)
def send_internal_note(thread_id: str, content: str):
    """Internal note in the chat = the same Comment the Notes tab writes (on the party's open record, else
    the thread). Nothing is sent to the customer."""
    _check_thread_access(thread_id)
    if not content or not content.strip():
        frappe.throw(_("Note content cannot be empty"))
    content = _sanitize_message(content, thread_id)
    from excom.excom.services.notes import add_note
    oi = frappe.db.get_value("Excom Thread", thread_id, "omni_identity")
    row = add_note(oi, content, thread_id)
    return {"success": True, "message_name": f"cmt:{row['name']}", "note": row}

@frappe.whitelist()
def pin_message(message_name: str):
    """Pin a message. Sets is_pinned=1 and pinned_by to current user."""
    _check_thread_access(frappe.db.get_value("Excom Message", message_name, "thread"))
    _check_send_access(frappe.db.get_value("Excom Message", message_name, "thread"))
    if not frappe.db.exists("Excom Message", message_name):
        frappe.throw(_("Message not found"))
    frappe.db.set_value("Excom Message", message_name, {
        "is_pinned": 1,
        "pinned_by": frappe.session.user,
    })
    thread = frappe.db.get_value("Excom Message", message_name, "thread")
    frappe.publish_realtime("excom:message_pinned", {
        "message": message_name, "thread": thread, "pinned": True,
    }, after_commit=True)
    return {"success": True}


@frappe.whitelist()
def unpin_message(message_name: str):
    """Unpin a message."""
    _check_thread_access(frappe.db.get_value("Excom Message", message_name, "thread"))
    _check_send_access(frappe.db.get_value("Excom Message", message_name, "thread"))
    if not frappe.db.exists("Excom Message", message_name):
        frappe.throw(_("Message not found"))
    frappe.db.set_value("Excom Message", message_name, {
        "is_pinned": 0,
        "pinned_by": "",
    })
    thread = frappe.db.get_value("Excom Message", message_name, "thread")
    frappe.publish_realtime("excom:message_pinned", {
        "message": message_name, "thread": thread, "pinned": False,
    }, after_commit=True)
    return {"success": True}


@frappe.whitelist()
def get_pinned_messages(thread_id: str):
    """Return all pinned messages for a thread."""
    _check_thread_access(thread_id)
    return frappe.db.sql(
        """
        SELECT m.name, m.content_text, m.direction, m.creation,
               m.message_type, m.created_by_user,
               u.full_name AS sender_name
        FROM `tabExcom Message` m
        LEFT JOIN `tabUser` u ON u.name = m.created_by_user
        WHERE m.thread = %(thread)s AND m.is_pinned = 1
        ORDER BY m.creation DESC
        """,
        {"thread": thread_id},
        as_dict=True,
    )


@frappe.whitelist()
def toggle_reaction(message_name: str, emoji: str):
    """
    Toggle the current user's reaction on a message.
    Reactions stored as JSON: {"emoji": ["user1", "user2"]}.
    """
    _check_thread_access(frappe.db.get_value("Excom Message", message_name, "thread"))
    _check_send_access(frappe.db.get_value("Excom Message", message_name, "thread"))
    if not frappe.db.exists("Excom Message", message_name):
        frappe.throw(_("Message not found"))

    raw = frappe.db.get_value("Excom Message", message_name, "reactions") or "{}"
    try:
        reactions = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except (json.JSONDecodeError, TypeError):
        reactions = {}

    user = frappe.session.user
    users_list = reactions.get(emoji, [])

    if user in users_list:
        users_list.remove(user)
        if not users_list:
            reactions.pop(emoji, None)
    else:
        users_list.append(user)
        reactions[emoji] = users_list

    frappe.db.set_value("Excom Message", message_name, "reactions", json.dumps(reactions))

    thread = frappe.db.get_value("Excom Message", message_name, "thread")
    frappe.publish_realtime("excom:message_reaction", {
        "message": message_name, "thread": thread, "reactions": reactions,
    }, after_commit=True)

    return {"success": True, "reactions": reactions}


@frappe.whitelist()
def get_tags():
    """Return all available Excom Tag records."""
    _check_excom_access()
    return frappe.get_all(
        "Excom Tag",
        fields=["name", "tag_name", "color", "description"],
        order_by="tag_name asc",
        limit=100,
    )


@frappe.whitelist()
def add_thread_tag(thread_id: str, tag_name: str):
    """Add a tag to a thread. Creates the Excom Tag if it doesn't exist."""
    _check_thread_access(thread_id)
    if not frappe.db.exists("Excom Thread", thread_id):
        frappe.throw(_("Thread not found"))

    if not frappe.db.exists("Excom Tag", tag_name):
        frappe.get_doc({
            "doctype": "Excom Tag",
            "tag_name": tag_name,
        }).insert()  # agents may create a tag; editing a shared one stays with a manager

    existing = frappe.db.exists(
        "Excom Thread Tag", {"parent": thread_id, "tag": tag_name}
    )
    if existing:
        return {"success": True, "already_exists": True}

    thread = frappe.get_doc("Excom Thread", thread_id)
    thread.append("tags", {
        "tag": tag_name,
        "added_by": frappe.session.user,
        "added_on": now_datetime(),
    })
    thread.save()
    return {"success": True}


@frappe.whitelist()
def remove_thread_tag(thread_id: str, tag_name: str):
    """Remove a tag from a thread."""
    _check_thread_access(thread_id)
    if not frappe.db.exists("Excom Thread", thread_id):
        frappe.throw(_("Thread not found"))

    thread = frappe.get_doc("Excom Thread", thread_id)
    thread.tags = [t for t in thread.tags if t.tag != tag_name]
    thread.save()
    return {"success": True}


@frappe.whitelist()
def get_thread_tags(thread_id: str):
    """Return tags for a specific thread."""
    _check_thread_access(thread_id)
    return frappe.db.sql(
        """
        SELECT tt.tag, t.color, t.tag_name
        FROM `tabExcom Thread Tag` tt
        JOIN `tabExcom Tag` t ON t.name = tt.tag
        WHERE tt.parent = %(thread_id)s
        ORDER BY tt.added_on ASC
        """,
        {"thread_id": thread_id},
        as_dict=True,
    )


@frappe.whitelist()
def get_related_documents(omni_identity: str):
    """
    Returns all transaction documents linked to an Omni Identity.

    Customer-side: Quotation, Sales Order, Delivery Note, Sales Invoice.
    Supplier-side: Request for Quotation, Purchase Order, Purchase Receipt, Purchase Invoice.
    """
    _check_identity_access(omni_identity)
    result = {
        "quotations": [],
        "sales_orders": [],
        "delivery_notes": [],
        "sales_invoices": [],
        "rfqs": [],
        "purchase_orders": [],
        "purchase_receipts": [],
        "purchase_invoices": [],
    }

    if not omni_identity:
        return result

    links = frappe.get_all(
        "Omni Identity Link",
        filters={"parent": omni_identity},
        fields=["linked_doctype", "linked_name"],
    )

    customer_names = [
        l.linked_name for l in links if l.linked_doctype == "Customer"
    ]
    supplier_names = [
        l.linked_name for l in links if l.linked_doctype == "Supplier"
    ]

    common_fields = ["name", "grand_total", "status", "currency"]
    date_field_map = {
        "Quotation": "transaction_date",
        "Sales Order": "transaction_date",
        "Delivery Note": "posting_date",
        "Sales Invoice": "posting_date",
        "Request for Quotation": "transaction_date",
        "Purchase Order": "transaction_date",
        "Purchase Receipt": "posting_date",
        "Purchase Invoice": "posting_date",
    }

    if customer_names:
        customer_doctypes = {
            "Quotation": ("quotations", "party_name", "customer_name"),
            "Sales Order": ("sales_orders", "customer", "customer_name"),
            "Delivery Note": ("delivery_notes", "customer", "customer_name"),
            "Sales Invoice": ("sales_invoices", "customer", "customer_name"),
        }
        for dt, (key, filter_field, name_field) in customer_doctypes.items():
            date_field = date_field_map[dt]
            fields = common_fields + [date_field, name_field]
            if dt == "Sales Invoice":
                fields.append("outstanding_amount")
            try:
                filters = {filter_field: ["in", customer_names], "docstatus": ["!=", 2]}
                if dt == "Quotation":
                    filters["quotation_to"] = "Customer"
                result[key] = frappe.get_all(
                    dt, filters=filters, fields=fields,
                    order_by=f"{date_field} desc", limit=15,
                )
            except Exception:
                pass

    if supplier_names:
        supplier_doctypes = {
            "Request for Quotation": ("rfqs", None, None),
            "Purchase Order": ("purchase_orders", "supplier", "supplier_name"),
            "Purchase Receipt": ("purchase_receipts", "supplier", "supplier_name"),
            "Purchase Invoice": ("purchase_invoices", "supplier", "supplier_name"),
        }
        for dt, (key, filter_field, name_field) in supplier_doctypes.items():
            date_field = date_field_map[dt]
            if dt == "Request for Quotation":
                try:
                    rfq_names = frappe.get_all(
                        "Request for Quotation Supplier",
                        filters={"supplier": ["in", supplier_names]},
                        pluck="parent",
                    )
                    if rfq_names:
                        result[key] = frappe.get_all(
                            dt,
                            filters={"name": ["in", list(set(rfq_names))], "docstatus": ["!=", 2]},
                            fields=common_fields + [date_field],
                            order_by=f"{date_field} desc",
                            limit=15,
                        )
                except Exception:
                    pass
            else:
                fields = common_fields + [date_field, name_field]
                if dt == "Purchase Invoice":
                    fields.append("outstanding_amount")
                try:
                    result[key] = frappe.get_all(
                        dt,
                        filters={filter_field: ["in", supplier_names], "docstatus": ["!=", 2]},
                        fields=fields,
                        order_by=f"{date_field} desc",
                        limit=15,
                    )
                except Exception:
                    pass

    return result


# ---------------------------------------------------------------------------
# Navbar config
# ---------------------------------------------------------------------------


@frappe.whitelist()
def get_navbar_config() -> dict:
    """Return navbar button config for the Frappe desk."""
    _check_excom_access()
    try:
        settings = frappe.get_single("Excom Settings")
        return {
            "show_navbar_button": bool(getattr(settings, "show_navbar_button", 1)),
            "gradient_from": getattr(settings, "logo_gradient_from", "#3b82f6") or "#3b82f6",
            "gradient_to": getattr(settings, "logo_gradient_to", "#8b5cf6") or "#8b5cf6",
        }
    except Exception:
        return {"show_navbar_button": True, "gradient_from": "#3b82f6", "gradient_to": "#8b5cf6"}


# ---------------------------------------------------------------------------
# Initiate outbound conversation
# ---------------------------------------------------------------------------


@frappe.whitelist()
@user_rate_limit(limit=120, seconds=60)
def get_inbox_accounts() -> list:
    """The inbox's account list: every number, mailbox and page this person can see conversations
    on, with what is open and unread on each — the folder pane of a mail client.

    Listed: accounts their teams are allowed on (or open to everyone), plus any account where a
    conversation of theirs happens to sit (a desk can be routed a chat on another team's number;
    they can read it there, but `can_send` is false). Counts follow the inbox exactly: the same
    visibility rule, open conversations only, the Other lane left out.
    """
    _check_excom_access()
    from excom.excom.doctype.excom_thread.excom_thread import open_accounts
    from excom.excom.services import inbox_lane

    params: dict = {}
    where = "t.status NOT IN ('Closed', 'Spam') AND " + inbox_lane.focused_clause("t")
    clause = visible_threads_clause(params, alias="t")
    if clause:
        where += " AND " + clause
    counts = {
        r.account: r
        for r in frappe.db.sql(
            f"""SELECT t.account, COUNT(*) AS open_threads, SUM(t.unread_count > 0) AS unread_threads
                FROM `tabExcom Thread` t WHERE {where} GROUP BY t.account""",
            params,
            as_dict=True,
        )
    }
    from excom.excom.channels.email import mailbox

    folders = mailbox.folder_counts(clause)
    manager = _is_manager()
    mine = None if manager else open_accounts(frappe.session.user)
    rows = frappe.get_all(
        "Excom Channel Account",
        fields=["name", "account_name", "channel", "status", "wa_display_phone", "email_address", "email_provider"],
        order_by="account_name asc",
    )
    out = []
    for a in rows:
        c = counts.get(a.name)
        listed = manager or a.name in mine or c
        if not listed or (a.status != "Active" and not c):
            continue
        out.append({
            "name": a.name,
            "label": a.account_name or a.name,
            "channel": a.channel,
            "identifier": a.wa_display_phone or a.email_address or "",
            "active": a.status == "Active",
            "open_threads": int(c.open_threads) if c else 0,
            "unread_threads": int(c.unread_threads or 0) if c else 0,
            "can_send": 1 if manager or a.name in (mine or set()) else 0,
            # Mail folders with something in them: drafts, scheduled, unread spam (mailboxes only).
            "folders": {k: v for k, v in (folders.get(a.name) or {}).items() if v} if a.channel == "email" else {},
            "server": (a.email_provider or "Gmail") if a.channel == "email" else "",
        })
    return out


@frappe.whitelist()
def get_channel_accounts(channel: str = "") -> list:
    """Return active channel accounts visible to the current user's teams.

    Visibility rules:
    - If an account has no entries in allowed_teams → visible to everyone
    - If it has entries → visible only to users whose teams (or ancestor teams)
      overlap with the allowed list
    - System Manager / Excom Admin see all accounts
    """
    _check_excom_access()
    filters = {"status": "Active"}
    if channel:
        filters["channel"] = channel

    accounts = frappe.get_all(
        "Excom Channel Account",
        filters=filters,
        fields=[
            "name", "account_name", "channel",
            "is_default_incoming", "is_default_outgoing",
            "wa_phone_id", "wa_display_phone", "email_address",
        ],
        order_by="is_default_outgoing desc, account_name asc",
    )

    user_roles = set(frappe.get_roles(frappe.session.user))
    if user_roles & {"System Manager", "Excom Admin"}:
        for a in accounts:
            a["identifier"] = a.get("wa_display_phone") or a.get("email_address") or a.get("wa_phone_id") or ""
        return accounts

    from excom.excom.doctype.excom_team.excom_team import get_user_teams_with_ancestors
    user_teams = set(get_user_teams_with_ancestors())

    visible = []
    for acc in accounts:
        allowed = frappe.get_all(
            "Excom Account Team",
            filters={"parenttype": "Excom Channel Account", "parent": acc.name},
            pluck="team",
        )
        if not allowed or user_teams & set(allowed):
            visible.append(acc)

    return visible


@frappe.whitelist()
def initiate_outbound(
    channel: str,
    omni_identity: str = "",
    display_name: str = "",
    phone: str = "",
    email: str = "",
    account: str = "",
) -> dict:
    """
    Start a new outbound conversation with an existing or new contact.

    Either provide an existing omni_identity, or provide display_name + phone/email
    to resolve/create one. Optionally specify an account; otherwise the default
    outgoing account for the channel is used.
    """
    _check_excom_access()

    if not channel:
        frappe.throw(_("Channel is required"))

    if channel not in ("whatsapp", "email"):
        frappe.throw(_("Channel must be 'whatsapp' or 'email'"))

    if not omni_identity and not phone and not email:
        frappe.throw(_("Provide an existing identity or at least a phone/email"))

    if channel == "whatsapp" and not phone and not omni_identity:
        frappe.throw(_("Phone number is required for WhatsApp conversations"))

    if channel == "email" and not email and not omni_identity:
        frappe.throw(_("Email is required for email conversations"))

    from excom.excom.doctype.omni_identity.omni_identity import resolve_identity
    from excom.excom.services.thread_service import upsert_thread
    from excom.excom.utils import get_channel_account

    if omni_identity:
        if not frappe.db.exists("Omni Identity", omni_identity):
            frappe.throw(_("Identity not found"))
        identity_name = omni_identity
    else:
        identity_name = resolve_identity(
            phone=phone,
            email=email,
            channel=channel,
            channel_user_id=phone or email,
            display_name=display_name or phone or email,
        )

    if account:
        account_doc = frappe.get_doc("Excom Channel Account", account)
    else:
        account_doc = get_channel_account(channel=channel, account_type="outgoing")

    if not account_doc:
        frappe.throw(_("No outgoing {0} account configured. Create one in Excom Channel Account.").format(channel))

    thread_name = upsert_thread(identity_name, channel, account_doc.name)

    user_roles = set(frappe.get_roles(frappe.session.user))
    is_new = not frappe.db.get_value("Excom Thread", thread_name, "assigned_to")
    if is_new:
        update_fields: dict = {"assigned_to": frappe.session.user}
        if not (user_roles & {"System Manager", "Excom Admin"}):
            from excom.excom.services.crm_visibility import team_for_user

            team = team_for_user(frappe.session.user)
            if team:
                update_fields["assigned_team"] = team
        frappe.db.set_value("Excom Thread", thread_name, update_fields, update_modified=False)

    frappe.db.commit()

    return {"thread_id": thread_name, "omni_identity": identity_name}


# ---------------------------------------------------------------------------
# WhatsApp template messaging
# ---------------------------------------------------------------------------


@frappe.whitelist()
def get_thread_channel_account(thread_id: str) -> dict:
    """Return channel account linked to a thread (for template filtering)."""
    _check_thread_access(thread_id)
    row = frappe.db.get_value(
        "Excom Thread",
        thread_id,
        ["channel", "account", "account_doctype"],
        as_dict=True,
    )
    if not row:
        frappe.throw(_("Thread not found"))
    return {
        "channel": row.get("channel") or "",
        "account": row.get("account") or "",
        "account_doctype": row.get("account_doctype") or "",
    }


@frappe.whitelist()
def get_whatsapp_templates(search: str = "", whatsapp_account: str = "") -> list:
    """Return approved WhatsApp templates with language variants and buttons.

    When ``whatsapp_account`` is set, only templates linked to that
    ``Excom Channel Account`` (primary or child table) are returned.
    """
    _check_excom_access()
    from excom.excom.whatsapp_template_utils import (
        body_variable_slot_count,
        get_body_variable_samples,
        get_header_variable_samples,
        header_variable_slot_count,
    )

    filters = {"status": "APPROVED"}
    if search:
        filters["template_name"] = ["like", f"%{search}%"]

    templates = frappe.get_all(
        "WhatsApp Templates",
        filters=filters,
        fields=[
            "name",
            "template_name",
            "actual_name",
            "template",
            "language_code",
            "category",
            "header_type",
            "sample_values",
            "body_variable_samples",
            "header_variable_samples",
            "field_names",
            "header",
            "footer",
            "whatsapp_account",
            "template_type",
            "lto_text",
            "lto_has_expiration",
            "call_permission_request",
            "card_header_format",
            "card_button_1_type",
            "card_button_2_type",
        ],
        order_by="template_name asc",
        limit=100,
    )

    if whatsapp_account:
        linked_parents = set(
            frappe.get_all(
                "WhatsApp Template Linked Account",
                filters={"channel_account": whatsapp_account},
                pluck="parent",
            )
        )
        primary_parents = set(
            frappe.get_all(
                "WhatsApp Templates",
                filters={"whatsapp_account": whatsapp_account, "status": "APPROVED"},
                pluck="name",
            )
        )
        allowed = linked_parents | primary_parents
        templates = [t for t in templates if t.name in allowed]

    all_names = [t.name for t in templates]
    buttons_by_parent: dict = {}
    if all_names:
        buttons = frappe.get_all(
            "WhatsApp Button",
            filters={"parent": ["in", all_names], "parenttype": "WhatsApp Templates"},
            fields=["parent", "button_type", "button_label", "website_url", "url_type", "example_url", "phone_number",
                    "example_code", "ttl_minutes"],
            order_by="idx asc",
        )
        for btn in buttons:
            buttons_by_parent.setdefault(btn.parent, []).append(btn)
    cards_by_parent: dict = {}
    carousel_names = [t.name for t in templates if t.get("template_type") in ("Media Carousel", "Product Carousel")]
    if carousel_names:
        for card in frappe.get_all(
            "WhatsApp Carousel Card",
            filters={"parent": ["in", carousel_names], "parenttype": "WhatsApp Templates"},
            fields=["parent", "card_body", "body_variable_samples", "button_1_text", "button_1_value",
                    "button_2_text", "button_2_value"],
            order_by="idx asc",
        ):
            cards_by_parent.setdefault(card.parent, []).append(card)

    lang_groups: dict = {}
    for t in templates:
        variables = get_body_variable_samples(t)
        header_samples = get_header_variable_samples(t)
        t["variable_count"] = body_variable_slot_count(t)
        t["header_variable_count"] = header_variable_slot_count(t)
        t["sample_variables"] = variables
        t["header_sample_variables"] = header_samples
        t["buttons"] = buttons_by_parent.get(t.name, [])
        t["template_type"] = t.get("template_type") or "Standard"
        t["cards"] = cards_by_parent.get(t.name, [])
        t["has_dynamic_url"] = any(
            b.get("url_type") == "Dynamic" for b in t["buttons"]
            if b.get("button_type") == "Visit Website"
        )

        key = t.actual_name or t.template_name
        if key not in lang_groups:
            lang_groups[key] = []
        lang_groups[key].append(t.language_code)

    for t in templates:
        key = t.actual_name or t.template_name
        t["available_languages"] = lang_groups.get(key, [t.language_code])

    return templates


@frappe.whitelist()
def get_subscriber_variable_fields() -> list:
    """Return Omni Identity fields available for per-subscriber variable mapping."""
    _check_excom_access()
    return [
        {"value": "subscriber.display_name", "label": "Display Name"},
        {"value": "subscriber.primary_phone", "label": "Phone"},
        {"value": "subscriber.primary_email", "label": "Email"},
        {"value": "subscriber.primary_whatsapp", "label": "WhatsApp Number"},
        {"value": "customer.customer_name", "label": "Customer Name"},
        {"value": "customer.customer_group", "label": "Customer Group"},
        {"value": "lead.lead_name", "label": "Lead Name"},
        {"value": "lead.company_name", "label": "Lead Company"},
        {"value": "supplier.supplier_name", "label": "Supplier Name"},
        {"value": "contact.first_name", "label": "Contact First Name"},
        {"value": "contact.last_name", "label": "Contact Last Name"},
    ]


@frappe.whitelist()
def search_template_library(
    search: str = "", topic: str = "", usecase: str = "", industry: str = "", language: str = "",
    whatsapp_account: str = "", after: str = "",
) -> dict:
    """Search Meta's template library (pre-written utility templates). Admins only: it is template management."""
    _check_admin_access()
    from excom.excom.services import whatsapp_template_library as lib

    return lib.search(account_name=whatsapp_account, search=search, topic=topic, usecase=usecase,
                      industry=industry, language=language, after=after)


@frappe.whitelist(methods=["POST"])
def create_template_from_library(
    library_template_name: str, template_name: str, language: str, whatsapp_account: str = "",
    button_inputs: str = "[]", body_inputs: str = "{}",
) -> dict:
    """Create a template from a library entry on Meta (Utility, approved at once) and store it here."""
    _check_admin_access()
    from excom.excom.services import whatsapp_template_library as lib

    try:
        buttons = json.loads(button_inputs) if isinstance(button_inputs, str) else button_inputs
        body = json.loads(body_inputs) if isinstance(body_inputs, str) else body_inputs
    except (json.JSONDecodeError, TypeError):
        frappe.throw(_("Button and body inputs must be JSON."))
    if buttons is not None and not isinstance(buttons, list):
        frappe.throw(_("Button inputs must be a JSON array."))
    return lib.create(library_template_name, template_name, language, account_name=whatsapp_account,
                      button_inputs=buttons or [], body_inputs=body or {})


@frappe.whitelist()
def send_template_to_thread(
    thread_id: str,
    template_name: str,
    variables: str = "[]",
    header_media_url: str = "",
    button_urls: str = "[]",
    header_location: str = "",
    extras: str = "{}",
) -> dict:
    """
    Send an approved WhatsApp template message on an existing thread.

    Args:
        thread_id: Excom Thread name
        template_name: WhatsApp Templates document name
        variables: JSON array -- header ``{{n}}`` values first (if any), then body values,
            in order of appearance within each section.
        header_media_url: Frappe file URL for IMAGE/VIDEO/DOCUMENT header attachments
        button_urls: JSON array of suffix strings for each dynamic URL button, in order
        header_location: JSON object ``{"latitude","longitude","name","address"}`` for LOCATION headers
        extras: JSON object for coupon, offer, carousel, catalogue, product and call-button values
            (see ``excom.excom.services.whatsapp_template_types``)
    """
    from excom.excom.services.whatsapp_template_types import parse_extras

    _check_thread_access(thread_id)
    extras_dict = parse_extras(extras)
    _check_send_access(thread_id)
    from excom.excom_ai import send_rules
    # AI agents: consent, own numbers, an approved template, and a WhatsApp opt-in (HLD-008)
    category = (frappe.db.get_value("WhatsApp Templates", template_name, "category") or "").upper()
    send_rules.check(thread_id, purpose="outreach" if category == "MARKETING" else "transactional", window=False,
        template=template_name)
    # an agent's values cleaned and the 1024-character limit checked again here, whoever edited them
    variables = send_rules.template_variables(template_name, variables)
    _claim_on_talk(thread_id)

    thread = frappe.db.get_value(
        "Excom Thread", thread_id,
        ["channel", "omni_identity", "account_doctype", "account"],
        as_dict=True,
    )
    if not thread:
        frappe.throw(_("Thread not found"))

    if thread.channel != "whatsapp":
        frappe.throw(_("Templates are only supported for WhatsApp"))

    if not thread.get("account"):
        frappe.throw(
            _("This thread has no WhatsApp channel account. Open a conversation on a linked WhatsApp number, then try again."),
            title=_("Cannot send template"),
        )

    account_doctype = thread.get("account_doctype") or "Excom Channel Account"

    template_doc = frappe.get_doc("WhatsApp Templates", template_name)

    from excom.excom.whatsapp_template_utils import template_is_linked_to_account

    if not template_is_linked_to_account(template_name, thread.account):
        frappe.throw(
            _("This template is not linked to the WhatsApp number used in this conversation ({0}).").format(
                thread.account or _("unknown")
            )
        )

    # the agent may only send files they can open themselves
    check_template_media_access(header_media_url, extras_dict)

    ht_upper = (template_doc.header_type or "").upper()
    if ht_upper in ("IMAGE", "VIDEO", "DOCUMENT") and not header_media_url:
        frappe.throw(
            _("This template requires a {0} attachment in the header").format(
                ht_upper.lower()
            )
        )

    location_data: dict | None = None
    if ht_upper == "LOCATION":
        try:
            location_data = json.loads(header_location) if isinstance(header_location, str) and header_location.strip() else None
        except (json.JSONDecodeError, TypeError):
            location_data = None
        if not location_data or not location_data.get("latitude") or not location_data.get("longitude"):
            frappe.throw(_("This template requires a location (latitude, longitude, name, address) in the header"))

    identity = frappe.get_doc("Omni Identity", thread.omni_identity)
    to_number = identity.primary_whatsapp or identity.primary_phone
    if not to_number:
        frappe.throw(_("No phone number on identity"))

    try:
        account = frappe.get_doc(account_doctype, thread.account)
    except frappe.DoesNotExistError:
        frappe.throw(
            _("Channel account {0} is missing or was deleted.").format(thread.account),
            title=_("Cannot send template"),
        )

    try:
        var_list = json.loads(variables) if isinstance(variables, str) else variables
    except (json.JSONDecodeError, TypeError):
        frappe.throw(_("Invalid template variables. Expected a JSON array of strings."))

    if not isinstance(var_list, list):
        frappe.throw(_("Template variables must be a JSON array"))

    try:
        btn_list = json.loads(button_urls) if isinstance(button_urls, str) else button_urls
    except (json.JSONDecodeError, TypeError):
        btn_list = []
    if not isinstance(btn_list, list):
        btn_list = []

    components = _build_template_components(template_doc, var_list, header_media_url, btn_list, location_data, account=account, extras=extras_dict)

    preview = _build_template_preview(template_doc, var_list, location_data, extras=extras_dict)
    now = now_datetime()

    from excom.excom.services.whatsapp_service import send_template_message as wa_send_template

    provider_message_id = ""
    delivery_status = "Sent"
    failure_reason = ""

    try:
        result = wa_send_template(
            account=account,
            to=to_number,
            template_name=template_doc.actual_name or template_doc.template_name,
            language_code=template_doc.language_code or "en_US",
            components=components,
            identity=thread.omni_identity,
        )
        provider_message_id = result.get("provider_message_id", "")
        delivery_status = result.get("status", "Sent")
    except ExcomConsentError as e:
        # shown to the agent; still an ExcomConsentError so automated callers (auto-ack) can tell
        frappe.throw(e.message, exc=ExcomConsentError, title=_("Opted out"))
    except ExcomRateLimitError as e:
        delivery_status = "Failed"
        failure_reason = f"Rate limit: {e.message}"
    except ExcomProviderError as e:
        delivery_status = "Failed"
        failure_reason = e.message
        frappe.log_error(
            title="send_template_to_thread provider error",
            message=f"{e.message}\nthread={thread_id}\ntemplate={template_name}\naccount={thread.account}",
        )

    msg = frappe.get_doc({
        "doctype": "Excom Message",
        "thread": thread_id,
        "omni_identity": thread.omni_identity,
        "channel": "whatsapp",
        "account_doctype": thread.account_doctype,
        "account": thread.account,
        "direction": "Outbound",
        "message_type": "Template",
        "provider_message_id": provider_message_id or None,
        "provider_timestamp": now,
        "content_text": preview,
        "media_file": header_media_url or None,
        "delivery_status": delivery_status,
        "failure_reason": failure_reason or None,
        "created_by_user": frappe.session.user,
        "template": template_name,
    })
    msg.insert(ignore_permissions=True)

    if delivery_status == "Failed":
        frappe.db.commit()
        frappe.throw(
            _(failure_reason or "WhatsApp send failed"),
            title=_("WhatsApp template"),
        )

    from excom.excom.services.thread_service import _auto_claim_thread
    thread_doc = frappe.db.get_value(
        "Excom Thread", thread_id, ["name", "assigned_to"], as_dict=True,
    )
    if thread_doc:
        _auto_claim_thread(thread_doc, frappe.session.user)

    frappe.db.sql(
        """
        UPDATE `tabExcom Thread`
        SET last_message_at = %(now)s,
            last_outbound_at = %(now)s,
            last_message_preview = %(preview)s,
            last_message_direction = 'Outbound',
            modified = %(now)s
        WHERE name = %(thread)s
        """,
        {"now": now, "preview": preview[:120], "thread": thread_id},
    )

    frappe.publish_realtime(
        "excom:message_sent",
        {"thread": thread_id, "message": msg.name, "direction": "Outbound", "preview": preview[:120]},
        after_commit=True,
    )

    frappe.db.commit()
    return {"success": True, "message_name": msg.name}


@frappe.whitelist()
def check_24h_window(thread_id: str) -> dict:
    """
    Check if the WhatsApp 24h messaging window is open for a thread.

    Returns:
        {"window_open": bool, "last_inbound_at": str or None, "hours_remaining": float or 0}
    """
    _check_thread_access(thread_id)
    thread = frappe.db.get_value("Excom Thread", thread_id, ["last_inbound_at", "channel", "account"], as_dict=True)
    if thread and thread.channel in ("instagram", "messenger"):
        from excom.excom.channels.meta_dm.service import window_status
        return window_status(thread)
    last_inbound = thread.last_inbound_at if thread else None
    if not last_inbound:
        return {"window_open": False, "last_inbound_at": None, "hours_remaining": 0}

    from frappe.utils import time_diff_in_seconds
    diff = time_diff_in_seconds(now_datetime(), last_inbound)
    window_seconds = 24 * 60 * 60
    remaining = max(0, window_seconds - diff)

    return {
        "window_open": diff < window_seconds,
        "last_inbound_at": str(last_inbound),
        "hours_remaining": round(remaining / 3600, 1),
    }


def _build_template_components(
    template_doc, body_variables: list, header_media_url: str = "",
    button_urls: list = None, location_data: dict = None, account=None,
    button_payloads: list = None, flow_actions: list = None,
    extras: dict = None, media_cache: dict = None,
) -> list:
    """Build Meta Cloud API ``components`` for template sends.

    *values* order: header variable values first, then body variable values,
    in order of first appearance in the template text. Works with both
    positional (``{{1}}``) and named (``{{sale_date}}``) placeholder syntax.

    Meta requires:
    - One ``text.text`` parameter per placeholder, in positional order.
    - Dynamic URL buttons must each include a ``button`` component with a text parameter.
    - Typical component order: header, body, then buttons.
    - VIDEO headers use ``video.link``; LOCATION headers use ``location`` object.
    - NAMED templates ({{rate}}) need ``parameter_name`` on every text parameter.

    button_payloads: one payload per Quick Reply button, in button order — sent back to us as
        ``button.payload`` when tapped (e.g. "RU:RU-0001:view"), so a reply is routed by its
        payload, never by the button text. Missing entries keep Meta's default (the button text).
    flow_actions: one dict per Flow button, in button order: {"flow_token": ..., "flow_action_data": {...}}.
    extras: coupon code, offer end, carousel cards, catalogue / product ids and call-button values
        (see ``whatsapp_template_types``). Checked here, before Meta sees the message.
    media_cache: {file_url: media ref} shared across the sends of one broadcast, so a card image
        is uploaded once, not once per recipient.
    """
    from excom.excom.services import whatsapp_template_types as wtt

    def _media(file_url):
        if media_cache is not None and file_url in media_cache:
            return dict(media_cache[file_url])
        ref = _header_media(account, file_url)
        if media_cache is not None:
            media_cache[file_url] = dict(ref)
        return ref

    typed = wtt.send_components(template_doc, extras or {}, account=account, media_fn=_media)
    from excom.excom.whatsapp_template_utils import (
        body_variable_slot_count,
        header_variable_slot_count,
        is_text_header,
    )

    from excom.excom.whatsapp_template_utils import ordered_placeholder_names

    header_names = ordered_placeholder_names(getattr(template_doc, "header", "") or "") if is_text_header(getattr(template_doc, "header_type", None)) else []
    body_names = ordered_placeholder_names(getattr(template_doc, "template", "") or "")
    named = bool(header_names + body_names) and not all(n.isdigit() for n in header_names + body_names)
    values = template_values(template_doc, body_variables)
    button_urls = list(button_urls or [])
    button_payloads = list(button_payloads or [])
    flow_actions = list(flow_actions or [])

    def _text(v, name=None):
        param = {"type": "text", "text": str(v)}
        if named and name:
            param["parameter_name"] = name
        return param

    h_n = header_variable_slot_count(template_doc)
    b_n = body_variable_slot_count(template_doc)
    need = h_n + b_n

    if len(values) < need:
        frappe.throw(
            _("This template needs {0} variable value(s) ({1} in the header, {2} in the body). You sent {3}.").format(
                need, h_n, b_n, len(values),
            ),
            title=_("WhatsApp template"),
        )

    header_vals = values[:h_n]
    body_vals = values[h_n : h_n + b_n]

    components: list = []
    ht = (getattr(template_doc, "header_type", None) or "").upper()

    if is_text_header(ht) and h_n:
        components.append({
            "type": "header",
            "parameters": [_text(v, header_names[i] if i < len(header_names) else None) for i, v in enumerate(header_vals)],
        })
    elif ht == "IMAGE" and header_media_url:
        components.append({
            "type": "header",
            "parameters": [{
                "type": "image",
                "image": _media(header_media_url),
            }],
        })
    elif ht == "VIDEO" and header_media_url:
        components.append({
            "type": "header",
            "parameters": [{
                "type": "video",
                "video": _media(header_media_url),
            }],
        })
    elif ht == "DOCUMENT" and header_media_url:
        filename = header_media_url.rsplit("/", 1)[-1] if "/" in header_media_url else "document"
        components.append({
            "type": "header",
            "parameters": [{
                "type": "document",
                "document": {
                    **_media(header_media_url),
                    "filename": filename,
                },
            }],
        })
    elif ht == "LOCATION" and location_data:
        components.append({
            "type": "header",
            "parameters": [{
                "type": "location",
                "location": {
                    "latitude": str(location_data.get("latitude", "")),
                    "longitude": str(location_data.get("longitude", "")),
                    "name": str(location_data.get("name", "")),
                    "address": str(location_data.get("address", "")),
                },
            }],
        })
    components.extend(typed["header"])  # PRODUCT header (single-product templates)

    if b_n:
        components.append({
            "type": "body",
            "parameters": [_text(v, body_names[i] if i < len(body_names) else None) for i, v in enumerate(body_vals)],
        })
    components.extend(typed["after_body"])  # limited-time offer expiry

    qr_idx = flow_idx = 0
    for i, btn in enumerate(template_doc.get("buttons") or []):
        if btn.button_type == "Quick Reply":
            payload = button_payloads[qr_idx] if qr_idx < len(button_payloads) else ""
            qr_idx += 1
            if payload:
                if len(str(payload)) > 256:
                    frappe.throw(_("Quick-reply payload is longer than 256 characters: {0}").format(str(payload)[:60]), title=_("WhatsApp template"))
                components.append({
                    "type": "button", "sub_type": "quick_reply", "index": str(i),
                    "parameters": [{"type": "payload", "payload": str(payload)}],
                })
        elif btn.button_type == "Flow":
            action = flow_actions[flow_idx] if flow_idx < len(flow_actions) else {}
            flow_idx += 1
            if action:
                components.append({
                    "type": "button", "sub_type": "flow", "index": str(i),
                    "parameters": [{"type": "action", "action": {k: v for k, v in action.items() if k in ("flow_token", "flow_action_data") and v}}],
                })

    url_idx = 0
    for i, btn in enumerate(template_doc.get("buttons") or []):
        if btn.button_type != "Visit Website" or btn.url_type != "Dynamic":
            continue
        if url_idx >= len(button_urls) or str(button_urls[url_idx] or "").strip() == "":
            frappe.throw(
                _('Template "{0}" has a dynamic URL button ({1}). Add the URL suffix parameter.').format(
                    template_doc.template_name or template_doc.name,
                    getattr(btn, "button_label", None) or _("button"),
                ),
                title=_("WhatsApp template"),
            )
        components.append({
            "type": "button",
            "sub_type": "url",
            "index": str(i),
            "parameters": [{"type": "text", "text": str(button_urls[url_idx]).strip()}],
        })
        url_idx += 1

    components.extend(typed["buttons"])  # copy code, catalogue, MPM, voice call
    components.extend(typed["carousel"])
    return components


def _get_site_url() -> str:
    """Derive public site URL from the current request or config.

    Priority: request origin > host_name in site_config > frappe.utils.get_url()
    """
    if frappe.request:
        scheme = frappe.request.headers.get("X-Forwarded-Proto", frappe.request.scheme)
        host = frappe.request.headers.get("X-Forwarded-Host") or frappe.request.host
        if host:
            return f"{scheme}://{host}".rstrip("/")

    return (frappe.conf.get("host_name") or frappe.utils.get_url()).rstrip("/")


def check_template_media_access(header_media_url: str = "", extras: dict = None, user: str = None) -> None:
    """Refuse private header or card media the user cannot read (File permission), and `..` paths.

    Inbox sends check the agent; a broadcast checks its owner when it is saved, because its job
    runs later as the owner or Administrator.
    """
    from excom.excom.services.whatsapp_service import check_file_access

    urls = [header_media_url]
    cards = (extras or {}).get("cards") if isinstance(extras, dict) else None
    if isinstance(cards, list):
        urls += [c.get("header_media") for c in cards if isinstance(c, dict)]
    for url in urls:
        if url and isinstance(url, str):
            check_file_access(url.strip(), user=user)


def _header_media(account, file_url: str) -> dict:
    """Template header media: upload local files to Meta and reference by id (a link Meta cannot fetch → 131053)."""
    if account is not None:
        from excom.excom.services.whatsapp_service import media_reference
        try:
            return media_reference(account, file_url)
        except Exception:
            # A link fallback would publish a private file (an invoice, a report) to the whole internet
            # so Meta can fetch it. Only public files may fall back to a link.
            if "/private/" in (file_url or ""):
                frappe.log_error(title="Excom: header media upload failed for a private file; not published", message=frappe.get_traceback())
                frappe.throw(_("Could not upload the attachment to WhatsApp. Private files are never made public; try again later."))
            frappe.log_error(title="Excom: header media upload failed, falling back to link", message=frappe.get_traceback())
    return {"link": _to_absolute_url(file_url)}


def _to_absolute_url(file_url: str) -> str:
    """Convert a Frappe file URL to a publicly accessible absolute URL.

    Private files are moved to public so Meta can download them.
    """
    if file_url.startswith("http"):
        return file_url

    site_url = _get_site_url()

    if "/private/" in file_url:
        file_name = frappe.db.get_value("File", {"file_url": file_url}, "name")
        if file_name:
            file_doc = frappe.get_doc("File", file_name)
            file_doc.is_private = 0
            file_doc.save(ignore_permissions=True)
            frappe.db.commit()
            return f"{site_url}{file_doc.file_url}"

    return f"{site_url}{file_url}"


def _replace_placeholders(text: str, values: list) -> str:
    """Replace ``{{...}}`` placeholders in *text* with *values* in first-appearance order.

    Works with both positional (``{{1}}``) and named (``{{sale_date}}``) params.
    """
    from excom.excom.whatsapp_template_utils import ordered_placeholder_names

    names = ordered_placeholder_names(text)
    for i, name in enumerate(names):
        if i < len(values):
            text = text.replace("{{" + name + "}}", str(values[i]))
    return text


def template_values(template_doc, variables) -> list:
    """Header values then body values, as a list, from a list or a {name: value} dict.

    A dict is for NAMED templates ({{date}}, {{summary}}): it is ordered by the placeholders, and a
    missing name is refused here rather than by Meta (131008).
    """
    if not isinstance(variables, dict):
        return list(variables or [])
    from excom.excom.whatsapp_template_utils import is_text_header, ordered_placeholder_names

    names = (ordered_placeholder_names(getattr(template_doc, "header", "") or "") if is_text_header(getattr(template_doc, "header_type", None)) else []) \
        + ordered_placeholder_names(getattr(template_doc, "template", "") or "")
    missing = [n for n in dict.fromkeys(names) if variables.get(n) in (None, "")]
    if missing:
        frappe.throw(_("Template {0} needs a value for: {1}").format(getattr(template_doc, "template_name", "") or getattr(template_doc, "name", ""), ", ".join(missing)), title=_("WhatsApp template"))
    return [variables[n] for n in names]


def _build_template_preview(template_doc, body_variables: list, location_data: dict = None, extras: dict = None) -> str:
    """Build a human-readable preview of the template with variables filled in.

    *body_variables* follows the inbox convention: header values first, then body values
    (or a {name: value} dict for named templates). *extras* adds the offer, code, cards and
    products as short lines under the body.
    """
    from excom.excom.whatsapp_template_utils import header_variable_slot_count, is_text_header

    body_variables = template_values(template_doc, body_variables)
    h_n = header_variable_slot_count(template_doc)
    header_vals = body_variables[:h_n]
    body_vals = body_variables[h_n:]

    parts: list[str] = []

    ht = (getattr(template_doc, "header_type", None) or "").upper()
    if is_text_header(ht):
        hdr = _replace_placeholders(template_doc.header or "", header_vals)
        if hdr.strip():
            parts.append(hdr.strip())
    elif ht == "LOCATION" and location_data:
        loc_name = location_data.get("name", "")
        loc_addr = location_data.get("address", "")
        loc_preview = " - ".join(p for p in (loc_name, loc_addr) if p)
        if loc_preview:
            parts.append(f"[Location: {loc_preview}]")

    parts.append(_replace_placeholders(template_doc.template or "", body_vals))

    from excom.excom.services.whatsapp_template_types import preview_lines

    parts.extend(preview_lines(template_doc, extras or {}))

    return "\n".join(parts)[:500]


@frappe.whitelist()
def retry_message(message_name: str = "") -> dict:
    """
    Retry a failed outbound message.

    Re-sends via the original provider and updates the same Excom Message record
    instead of creating a duplicate.
    """
    _check_thread_access(frappe.db.get_value("Excom Message", message_name, "thread"))
    _check_send_access(frappe.db.get_value("Excom Message", message_name, "thread"))

    if not message_name:
        frappe.throw(_("message_name is required"))

    from excom.excom.services.delivery_watchdog import retry_failed_message
    return retry_failed_message(message_name)


@frappe.whitelist()
def mark_spam(thread_id: str = "", omni_identity: str = "") -> dict:
    """
    Mark a thread (and its sender identity) as spam.

    Sets thread status to Spam and flags the Omni Identity so future
    messages from this sender are auto-filtered.
    """
    _check_thread_access(thread_id)

    if not thread_id:
        frappe.throw(_("thread_id is required"))

    thread = frappe.get_doc("Excom Thread", thread_id)

    frappe.db.set_value("Excom Thread", thread_id, {
        "status": "Spam",
        "modified": frappe.utils.now_datetime(),
    })

    identity = omni_identity or thread.omni_identity
    if identity:
        frappe.db.set_value("Omni Identity", identity, "is_spam", 1)

    from excom.excom.channels.email import mailbox
    mailbox.move_thread(thread_id, "spam")
    frappe.db.commit()
    return {"success": True, "status": "Spam"}


@frappe.whitelist()
def archive_thread(thread_id: str = "") -> dict:
    """Archive a thread — hides it from active inbox without deleting."""
    _check_thread_access(thread_id)

    if not thread_id:
        frappe.throw(_("thread_id is required"))

    frappe.db.set_value("Excom Thread", thread_id, {
        "status": "Closed",
        "modified": frappe.utils.now_datetime(),
    })

    from excom.excom.channels.email import mailbox
    mailbox.move_thread(thread_id, "archive")
    frappe.db.commit()
    return {"success": True, "status": "Closed"}


@frappe.whitelist()
def unarchive_thread(thread_id: str = "") -> dict:
    """Reopen an archived (Closed) thread."""
    _check_thread_access(thread_id)
    if not thread_id:
        frappe.throw(_("thread_id is required"))
    frappe.db.set_value("Excom Thread", thread_id, "status", "Open")
    from excom.excom.channels.email import mailbox
    mailbox.move_thread(thread_id, "inbox")
    frappe.db.commit()
    return {"ok": True}


@frappe.whitelist(methods=["POST"])
def not_spam(thread_id: str = "") -> dict:
    """Out of Spam, back to the inbox (and the mailbox's Inbox); the sender is trusted again."""
    _check_thread_access(thread_id)
    row = frappe.db.get_value("Excom Thread", thread_id, ["omni_identity"], as_dict=True)
    frappe.db.set_value("Excom Thread", thread_id, "status", "Open")
    if row and row.omni_identity:
        frappe.db.set_value("Omni Identity", row.omni_identity, "is_spam", 0)
    from excom.excom.channels.email import mailbox
    mailbox.move_thread(thread_id, "not_spam")
    frappe.db.commit()
    frappe.publish_realtime("excom:thread_updated", {"thread": thread_id, "event": "not_spam"}, after_commit=True)
    return {"ok": True, "status": "Open"}


@frappe.whitelist(methods=["POST"])
def trash_thread(thread_id: str = "") -> dict:
    """Delete an email conversation the way a mail app does: its emails go to Trash (here and in
    the mailbox) and the conversation leaves the inbox. Restore brings it back."""
    _check_thread_access(thread_id)
    if frappe.db.get_value("Excom Thread", thread_id, "channel") != "email":
        frappe.throw(_("Only email conversations have a Trash"))
    from excom.excom.channels.email import mailbox
    frappe.db.set_value("Excom Thread", thread_id, {"status": "Closed", "closed_at": frappe.utils.now_datetime()})
    mailbox.move_thread(thread_id, "trash")
    frappe.db.commit()
    frappe.publish_realtime("excom:thread_updated", {"thread": thread_id, "event": "trash"}, after_commit=True)
    return {"ok": True}


@frappe.whitelist(methods=["POST"])
def restore_thread(thread_id: str = "") -> dict:
    """Out of Trash: their emails back to Inbox, ours to Sent; the conversation opens again."""
    _check_thread_access(thread_id)
    from excom.excom.channels.email import mailbox
    mailbox.move_thread(thread_id, "restore")
    frappe.db.set_value("Excom Thread", thread_id, {"status": "Open", "closed_at": None})
    frappe.db.commit()
    frappe.publish_realtime("excom:thread_updated", {"thread": thread_id, "event": "restore"}, after_commit=True)
    return {"ok": True}


@frappe.whitelist()
def delete_thread(thread_id: str = "") -> dict:
    """
    Delete a thread and all its messages. Restricted to System Manager.
    """
    _check_excom_access()

    user_roles = set(frappe.get_roles(frappe.session.user))
    if "System Manager" not in user_roles:
        frappe.throw(
            _("Only System Managers can delete threads"),
            frappe.PermissionError,
        )

    if not thread_id:
        frappe.throw(_("thread_id is required"))

    frappe.db.delete("Excom Message", {"thread": thread_id})
    frappe.delete_doc("Excom Thread", thread_id, force=True)

    frappe.db.commit()
    return {"success": True}


@frappe.whitelist(methods=["POST"])
def set_inbox_lane(thread_ids, lane: str = ""):
    """Move conversations to Other (lane="Other") or back to the main inbox (lane=""), for good:
    new mail from the sender no longer changes it. Same access rule as replying."""
    _check_excom_access()
    from excom.excom.services import inbox_lane

    ids = frappe.parse_json(thread_ids) if isinstance(thread_ids, str) else list(thread_ids or [])
    if isinstance(ids, str):
        ids = [ids]
    for t in ids:
        _check_thread_access(t)
    inbox_lane.set_lane(ids, lane)
    for t in ids:
        frappe.publish_realtime("excom:thread_updated", {"thread": t, "event": "lane"}, after_commit=True)
    return {"lane": inbox_lane.OTHER if lane == inbox_lane.OTHER else "", "threads": len(ids)}

