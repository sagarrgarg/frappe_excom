"""Files sent with an email from Excom.

The composer uploads each file as a private Frappe File and keeps its URL on the email (and on its
draft). Sending reads the files back here, as the person sending: a file they may not read is
refused, so a URL typed into the request cannot mail out somebody else's document. The providers
(Gmail, JMAP) build the message from what `load` returns:

    [{"filename", "mime_type", "content" (bytes), "file_url", "size"}]
"""

from __future__ import annotations

import json
import mimetypes

import frappe
from frappe import _

MAX_TOTAL = 20 * 1024 * 1024  # what most mail servers take in one message, after encoding, with room to spare
MAX_FILES = 10


def mb(size: int) -> str:
	return f"{size / (1024 * 1024):.1f} MB"


def urls(value) -> list[str]:
	"""The file URLs in a JSON string or a list, of strings or {"url", "name"}; each once, in order."""
	if not value:
		return []
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except ValueError:
			value = [value]
	out = []
	for item in value if isinstance(value, list) else [value]:
		url = (item.get("url") or item.get("file_url") if isinstance(item, dict) else item) or ""
		url = str(url).strip()
		if url and url not in out:
			out.append(url)
	return out


def load(value) -> list[dict]:
	"""Read the files to attach. Throws when one is missing, may not be read, or they are too big together."""
	wanted = urls(value)
	if len(wanted) > MAX_FILES:
		frappe.throw(_("An email can carry up to {0} files.").format(MAX_FILES))
	files, total = [], 0
	for url in wanted:
		name = frappe.db.get_value("File", {"file_url": url, "is_folder": 0}, "name", order_by="creation desc")
		if not name:
			frappe.throw(_("The file {0} is no longer there. Attach it again.").format(url.rsplit("/", 1)[-1]),
				frappe.DoesNotExistError)
		doc = frappe.get_doc("File", name)
		if not frappe.has_permission("File", "read", doc=doc):
			frappe.throw(_("You may not send the file {0}.").format(doc.file_name), frappe.PermissionError)
		content = doc.get_content()
		if isinstance(content, str):
			content = content.encode()
		total += len(content)
		if total > MAX_TOTAL:
			frappe.throw(_("The files come to more than {0}, the most one email can carry. Send the big ones as a link.").format(
				mb(MAX_TOTAL)))
		files.append({
			"filename": doc.file_name or url.rsplit("/", 1)[-1],
			"mime_type": mimetypes.guess_type(doc.file_name or url)[0] or "application/octet-stream",
			"content": content, "file_url": url, "size": len(content),
		})
	return files


def listed(files: list[dict]) -> list[dict]:
	"""What the sent message records about its files (never the bytes)."""
	return [{"filename": f["filename"], "file_url": f["file_url"], "size": f["size"]} for f in files]
