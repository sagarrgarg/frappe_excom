import type { EmailAttachment, EmailDraft } from "../components/record/Composer";

/** The email with this file added (once). With no email open yet, one is started to `defaultTo`. */
export function withFile(draft: EmailDraft | null, file: EmailAttachment, defaultTo: string): EmailDraft {
  const base: EmailDraft = draft ?? { to: defaultTo, subject: "", cc: "", inReplyToGmailId: "" };
  const have = base.attachments ?? [];
  if (have.some((a) => a.url === file.url)) return base;
  return { ...base, attachments: [...have, { url: file.url, name: file.name || file.url.split("/").pop() || "file" }] };
}

/** The email without this file. */
export function withoutFile(draft: EmailDraft, url: string): EmailDraft {
  return { ...draft, attachments: (draft.attachments ?? []).filter((a) => a.url !== url) };
}
