import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useFrappePostCall } from "frappe-react-sdk";
import { useFrappeGetCall } from "@/lib/api";
import { toast } from "sonner";
import { MessageSquare, ListTodo, StickyNote, History, Lock, ArrowRightLeft, Tag, Sparkles, ExternalLink, AlertOctagon, Archive, ArchiveRestore, Trash2, Copy, Eye, EyeOff, UserPlus, PanelRight, Loader2, Ban, ShieldCheck, Inbox, MailMinus, MailCheck, Undo2 } from "lucide-react";
import { RecordHeader } from "./RecordHeader";
import { ContextLine } from "./ContextStrip";
import { MessageFeed } from "./MessageFeed";
import { Composer, type EmailDraft } from "./Composer";
import { withFile } from "../../lib/emailFiles";
import { ActiveCallCard } from "../voice/ActiveCallCard";
import { AgentStrip, AgentProposals } from "./AgentStrip";
import { TasksTab } from "./TasksTab";
import { NotesTab } from "./NotesTab";
import { ActivityTab } from "./ActivityTab";
import { TransferDialog } from "./TransferDialog";
import { CloseDialog } from "./CloseDialog";
import { useIdentityContact } from "../../hooks/useIdentityContact";
import { MessageSquarePlus } from "lucide-react";
import type { UnifiedContact } from "../../types";
import { AIAssistantDrawer } from "../AIAssistantDrawer";
import { DetailsTab } from "../crm/DetailsTab";
import { useIdentityRecords, useCrmActions, useCrmOptions } from "../../hooks/useCrm";
import { UserPlus2, ArrowUpRight, Tags } from "lucide-react";
import { SegmentedControl, EmptyState, Button, Modal, type MenuGroup } from "../primitives";
import { TagManager } from "../TagManager";
import { useInbox } from "../shell/InboxProvider";
import { useIdentityMessages, type FeedMessage } from "../../hooks/useIdentityMessages";
import { useRecordRef, deskUrl } from "../../hooks/useRecordLinks";
import { useTasks } from "../../hooks/useTasks";
import { useFileUpload } from "../../hooks/useFileUpload";
import { useThreads } from "../../hooks/useContacts";
import { hasRole } from "../../lib/ui-flag";
import type { Account } from "../../types";
import { toastError } from "../ErrorDialog";

type Tab = "chat" | "tasks" | "notes" | "activity" | "ai" | "details";

/**
 * RecordPane — header (48) + context strip (28) + tabs (36) = 112px of chrome, then the merged feed + composer.
 * Chat / Tasks / Notes / Activity / AI are tabs here at every width; the side pane holds only the contact
 * profile. Details tab is present but flagged off until P3.
 */
export function RecordPane() {
  const { bp, selected, selectedId, closeRecord, refresh: refreshThreads, toggleDetails, setDetailsOpen } = useInbox();
  const [sp, setSp] = useSearchParams();
  const tab = ((sp.get("tab") as Tab) || "chat");
  const setTab = (t: Tab) => { const n = new URLSearchParams(sp); if (t === "chat") n.delete("tab"); else n.set("tab", t); setSp(n, { replace: true }); };

  // Deep link fallback: if the record isn't in the filtered list, try an unfiltered fetch once.
  const { unifiedContacts: fallback, isLoading: fallbackLoading } = useThreads("", "", "", "", "", "", "", "", false, !selected);
  const { unifiedContacts: fallbackArchived } = useThreads("", "", "", "", "", "", "", "", true, !selected);
  const listed = selected || fallback.find((c) => c.id === selectedId) || fallbackArchived.find((c) => c.id === selectedId) || null;
  // Still nothing: a contact with no conversation yet (migrated lead, web-form lead, promoted contact).
  const { contact: identityContact, isLoading: identityLoading } = useIdentityContact(selectedId, !listed && !fallbackLoading);
  const contact = listed || identityContact;

  if (!contact) {
    return (
      <div className="flex-1 flex items-center justify-center bg-surface">
        {fallbackLoading || identityLoading ? <Loader2 className="size-5 animate-spin text-ink-3" /> : (
          <EmptyState icon={<MessageSquare />} title="Conversation not in your inbox" hint="It may be closed, marked spam, or outside your teams." action={<Button size="sm" onClick={closeRecord}>Back to inbox</Button>} />
        )}
      </div>
    );
  }
  return <RecordBody key={contact.id} contact={contact} tab={tab} setTab={setTab} bp={bp} closeRecord={closeRecord} refreshThreads={refreshThreads} toggleDetails={toggleDetails} setDetailsOpen={setDetailsOpen} sp={sp} setSp={setSp} />;
}

function RecordBody({ contact, tab, setTab, bp, closeRecord, refreshThreads, toggleDetails, setDetailsOpen, sp, setSp }: any) {
  const wide = bp === "wide";
    const drill = bp === "phone" || bp === "tablet";
  const { messages, isLoading, refresh, autoClaimed, error: feedError, failedThreads, canLoadOlder, loadOlder, loadingOlder } = useIdentityMessages(contact);
  const { record } = useRecordRef(contact.id, contact.contactName);
  const { open: openTasks } = useTasks(record);
  const { records: crmRecords, primary: crmPrimary, refresh: refreshCrm } = useIdentityRecords(contact.id);
  const crmOpts = useCrmOptions();
  const crm = useCrmActions(() => { refreshCrm(); refreshThreads(); });
  const [classifyOpen, setClassifyOpen] = useState(false);
  const [classifyType, setClassifyType] = useState("");
  const threadIds = useMemo(() => contact.allAccounts.map((a: Account) => a.id), [contact.allAccounts]);

  // Reply via: ?via=<threadId> → last inbound message's thread → first account.
  const viaParam = sp.get("via");
  const defaultVia = useMemo(() => {
    const fromParam = contact.allAccounts.find((a: Account) => a.id === viaParam);
    if (fromParam) return fromParam;
    const lastInbound = [...messages].reverse().find((m) => m.sender === "contact");
    return contact.allAccounts.find((a: Account) => a.id === lastInbound?.threadId) || contact.allAccounts[0] || null;
  }, [contact.allAccounts, viaParam, messages]);
  const [via, setViaState] = useState<Account | null>(defaultVia);
  useEffect(() => { if (!viaParam && !messages.length) setViaState(defaultVia); }, [defaultVia, viaParam, messages.length]);
  useEffect(() => { setViaState(defaultVia); /* once messages arrive */ // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isLoading]);
  const setVia = (a: Account) => { setViaState(a); const n = new URLSearchParams(sp); n.set("via", a.id); setSp(n, { replace: true }); };

  const [channelFilter, setChannelFilter] = useState("");
  const [pendingText, setPendingText] = useState<string | null>(null);
  const [replyingTo, setReplyingTo] = useState<FeedMessage | null>(null);
  const [emailDraft, setEmailDraft] = useState<EmailDraft | null>(null);
  const [optimistic, setOptimistic] = useState<{ id: string; content: string; timestamp: Date }[]>([]);
  const [transferOpen, setTransferOpen] = useState(false);
  const [closeOpen, setCloseOpen] = useState(false);
  const { call: reopenCall } = useFrappePostCall("excom.excom.api.record.reopen_conversation");
  const [tagsOpen, setTagsOpen] = useState(false);

  const { call: sendMessage } = useFrappePostCall("excom.excom.api.chat.send_message");
  const { call: spamCall } = useFrappePostCall("excom.excom.api.chat.mark_spam");
  const { call: archiveCall } = useFrappePostCall("excom.excom.api.chat.archive_thread");
  const { call: unarchiveCall } = useFrappePostCall("excom.excom.api.chat.unarchive_thread");
  const archived = contact.threads?.[0]?.status === "Closed";
  const { call: deleteCall } = useFrappePostCall("excom.excom.api.chat.delete_thread");
  const { call: markRead } = useFrappePostCall("excom.excom.api.chat.mark_read");
  const { call: markUnread } = useFrappePostCall("excom.excom.api.chat.mark_unread");
  const { call: assignCall } = useFrappePostCall("excom.excom.api.chat.assign_thread");
  const { call: laneCall } = useFrappePostCall("excom.excom.api.chat.set_inbox_lane");
  const { call: trashCall } = useFrappePostCall("excom.excom.api.chat.trash_thread");
  const { call: notSpamCall } = useFrappePostCall("excom.excom.api.chat.not_spam");
  // Email conversations get a mail app's Delete (to Trash, here and in the mailbox) and Not spam.
  const mailThreads: string[] = contact.allAccounts.filter((a: Account) => a.channel === "email").map((a: Account) => a.id);
  const spamNow = contact.threads?.[0]?.status === "Spam";
  const { filters: inboxFilters } = useInbox();
  const fromTrash = inboxFilters.folder === "trash";
  const { call: restoreCall } = useFrappePostCall("excom.excom.api.chat.restore_thread");
  const laneOther = (contact.threads?.length ?? 0) > 0 && contact.threads.every((t: { inbox_lane?: string }) => t.inbox_lane === "Other");
  // Block on WhatsApp: per number, so it acts on the WhatsApp conversation being replied on (or the first one).
  const waThread: string | undefined = (via?.channel === "whatsapp" ? via.id : undefined) || contact.allAccounts.find((a: Account) => a.channel === "whatsapp")?.id;
  const { data: waBlock, mutate: mutateWaBlock } = useFrappeGetCall<{ message: { whatsapp: boolean; blocked: boolean } }>(
    waThread ? "excom.excom.api.whatsapp_account.thread_block_status" : null, waThread ? { thread_id: waThread } : undefined, waThread ? `wa-block:${waThread}` : null, { revalidateOnFocus: false });
  const { call: waBlockCall } = useFrappePostCall("excom.excom.api.whatsapp_account.block_thread_contact");
  const { call: waUnblockCall } = useFrappePostCall("excom.excom.api.whatsapp_account.unblock_thread_contact");

  const claimedOnce = useRef(false);
  useEffect(() => {
    if (autoClaimed.length && !claimedOnce.current) { claimedOnce.current = true; toast.success("Assigned to you", { duration: 2500 }); refreshThreads(); }
  }, [autoClaimed, refreshThreads]);

  const onSent = useCallback(() => { refresh(); refreshThreads(); }, [refresh, refreshThreads]);
  const onOptimistic = useCallback((o: { id: string; content: string; timestamp: Date } | null, remove?: string) => {
    setOptimistic((prev) => { let next = prev; if (remove) next = next.filter((x) => x.id !== remove); if (o) next = [...next, o]; return next; });
  }, []);

  const fileUpload = useFileUpload(useCallback(async (fileUrl: string, messageType: string, fileName: string) => {
    if (!via) return;
    if (via.channel === "email") {
      // Email: the file joins the email being written and goes when it is sent (api.email.send_email).
      setEmailDraft((d) => withFile(d, { url: fileUrl, name: fileName }, contact.contactInfo.email || ""));
      toast.success(`${fileName || "File"} attached — it goes when you send the email`, { duration: 2500 });
      return;
    }
    try { await sendMessage({ thread_id: via.id, message: "", message_type: messageType, media_url: fileUrl }); onSent(); }
    catch (err) { toastError(err, "Failed to send attachment"); }
  }, [via, sendMessage, onSent, contact.contactInfo.email]));

  const onReplyEmail = useCallback((gmailId: string, subject: string, to: string, threadId: string) => {
    const acc = contact.allAccounts.find((a: Account) => a.id === threadId);
    if (acc) setVia(acc);
    setEmailDraft({ to, subject, cc: "", inReplyToGmailId: gmailId });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [contact.allAccounts]);

  const all = (fn: (id: string) => Promise<unknown>) => Promise.all(threadIds.map(fn));
  const unread = contact.totalUnreadCount > 0;
  // Grouped by job (2026-12-20): the lead's next step, the chat, more, then closing it. "Details" was the
  // header's profile button twice, and "Archive without outcome" was Close without saying how it ended.
  const menuGroups: MenuGroup[] = [
    [
      ...(!crmPrimary ? [{ id: "promote", label: "Promote to Lead", icon: <UserPlus2 />, onSelect: async () => { const r = await crm.promoteThread(via?.id || contact.activeAccountId); if (r) setTab("details"); } }] : []),
      ...(crmPrimary?.doctype === "Lead" ? [{ id: "classify", label: crmPrimary.customer_type ? `Classify (${crmPrimary.customer_type})` : "Classify lead…", icon: <Tags />, onSelect: () => setClassifyOpen(true) }] : []),
      ...(crmPrimary?.doctype === "Lead" && crmPrimary.customer_type ? [{ id: "convert", label: "Convert to Opportunity", icon: <ArrowUpRight />, onSelect: async () => { await crm.convert(crmPrimary, "Opportunity"); setTab("details"); } }] : []),
      ...(crmPrimary?.doctype === "Lead" && crmPrimary.customer_type === "Online B2C" ? [{ id: "tocust", label: "Convert to Customer", icon: <ArrowUpRight />, onSelect: async () => { await crm.convert(crmPrimary, "Customer"); } }] : []),
      ...(crmPrimary?.doctype === "Opportunity" ? [{ id: "quote", label: "Create Quotation (Desk)", icon: <ArrowUpRight />, onSelect: async () => { const r: any = await crm.convert(crmPrimary, "Quotation"); if (r?.message?.ref) window.open(deskUrl(r.message.ref.doctype, r.message.ref.name), "_blank"); } }] : []),
    ],
    [
      { id: "assign", label: "Assign to me", icon: <UserPlus />, shortcut: "a", onSelect: async () => { try { await all((id) => assignCall({ thread_id: id })); toast.success("Assigned to you"); refreshThreads(); } catch (err) { toastError(err, "Failed"); } } },
      { id: "transfer", label: "Transfer…", icon: <ArrowRightLeft />, onSelect: () => setTransferOpen(true) },
      { id: "tags", label: "Tags…", icon: <Tag />, onSelect: () => setTagsOpen(true) },
      { id: "read", label: unread ? "Mark as read" : "Mark as unread", icon: unread ? <EyeOff /> : <Eye />, onSelect: async () => { await all((id) => (unread ? markRead : markUnread)({ thread_id: id })); refreshThreads(); } },
      { id: "lane", label: laneOther ? "Move to inbox" : "Move to Other", icon: laneOther ? <Inbox /> : <MailMinus />, hint: laneOther ? "New mail from them stays in the inbox" : "Newsletters and notifications: out of the inbox and its count", onSelect: async () => { try { await laneCall({ thread_ids: JSON.stringify(threadIds), lane: laneOther ? "" : "Other" }); toast.success(laneOther ? "Moved to the inbox" : "Moved to Other"); refreshThreads(); } catch (err) { toastError(err, "Could not move it"); } } },
    ],
    [
      { id: "activity", label: "Activity log", icon: <History />, onSelect: () => setTab("activity") },
      { id: "ai", label: "AI assist", icon: <Sparkles />, onSelect: () => setTab("ai") },
      { id: "copy", label: "Copy contact", icon: <Copy />, onSelect: () => navigator.clipboard?.writeText(contact.contactInfo.phone || contact.contactInfo.email || contact.contactName).then(() => toast.success("Copied")) },
      { id: "desk", label: "Open in Desk", icon: <ExternalLink />, onSelect: () => window.open(record ? deskUrl(record.doctype, record.name) : deskUrl("Omni Identity", contact.id), "_blank") },
    ],
    [
      archived
        ? { id: "unarchive", label: "Reopen", icon: <ArchiveRestore />, onSelect: async () => { try { await reopenCall({ omni_identity: contact.id }); toast.success("Reopened — back in the inbox"); refreshThreads(); } catch (err) { try { await all((id) => unarchiveCall({ thread_id: id })); refreshThreads(); } catch { toastError(err, "Failed"); } } } }
        : { id: "close", label: "Close…", icon: <Archive />, shortcut: "e", onSelect: () => setCloseOpen(true) },
      ...(waThread && waBlock?.message?.whatsapp ? [waBlock.message.blocked
        ? { id: "wa-unblock", label: "Unblock on WhatsApp", icon: <ShieldCheck />, onSelect: async () => { try { await waUnblockCall({ thread_id: waThread }); toast.success("Unblocked on WhatsApp"); void mutateWaBlock(); } catch (err) { toastError(err, "Could not unblock"); } } }
        : { id: "wa-block", label: "Block on WhatsApp", icon: <Ban />, danger: true, hint: "Only someone who wrote in the last 24 hours", onSelect: async () => { if (!window.confirm("Block this person on WhatsApp? They will not be able to message or call this number, and you will not be able to message them.")) return; try { await waBlockCall({ thread_id: waThread }); toast.success("Blocked on WhatsApp"); void mutateWaBlock(); } catch (err) { toastError(err, "Could not block"); } } }] : []),
      spamNow
        ? { id: "notspam", label: "Not spam", icon: <MailCheck />, onSelect: async () => { try { await all((id) => notSpamCall({ thread_id: id })); toast.success("Not spam — back in the inbox"); refreshThreads(); } catch (err) { toastError(err, "Failed"); } } }
        : { id: "spam", label: "Mark as spam", icon: <AlertOctagon />, danger: true, onSelect: async () => { try { await all((id) => spamCall({ thread_id: id })); toast.success("Marked as spam"); closeRecord(); refreshThreads(); } catch (err) { toastError(err, "Failed"); } } },
      ...(mailThreads.length && fromTrash ? [{ id: "restore", label: "Restore from Trash", icon: <Undo2 />, onSelect: async () => { try { await Promise.all(mailThreads.map((id) => restoreCall({ thread_id: id }))); toast.success("Restored to the inbox"); refreshThreads(); } catch (err) { toastError(err, "Could not restore"); } } }] : []),
      ...(mailThreads.length && !fromTrash ? [{ id: "trash", label: "Delete email", icon: <Trash2 />, danger: true, hint: "To Trash, here and in the mailbox; Restore from Trash", onSelect: async () => { try { await Promise.all(mailThreads.map((id) => trashCall({ thread_id: id }))); toast.success("Moved to Trash"); closeRecord(); refreshThreads(); } catch (err) { toastError(err, "Could not delete"); } } }] : []),
      ...(hasRole("System Manager") && !mailThreads.length ? [{ id: "delete", label: "Delete", icon: <Trash2 />, danger: true, onSelect: async () => { if (!window.confirm("Delete this conversation and all its threads?")) return; try { await all((id) => deleteCall({ thread_id: id })); toast.success("Deleted"); closeRecord(); refreshThreads(); } catch (err) { toastError(err, "Failed"); } } }] : []),
    ],
  ];

  // Four tabs that are used every day. Activity (the audit trail) and AI assist are opened from ⋯
  // and show up as a fifth tab only while open — six tabs did not fit a phone, and the last two
  // were cut off on every conversation.
  const segments = [
    { value: "chat" as Tab, label: "Chat", icon: <MessageSquare /> },
    { value: "tasks" as Tab, label: "Tasks", icon: <ListTodo />, count: openTasks.length },
    { value: "details" as Tab, label: crmPrimary ? crmPrimary.doctype : "Lead", icon: crmPrimary ? <Tags /> : <Lock />, disabled: false, hint: crmPrimary ? `${crmPrimary.doctype} ${crmPrimary.name}` : "No lead yet — Promote to Lead from ⋯" },
    ...(tab === "activity" ? [{ value: "activity" as Tab, label: "Activity", icon: <History /> }] : []),
    ...(tab === "ai" ? [{ value: "ai" as Tab, label: "AI", icon: <Sparkles /> }] : []),
  ];
  // Notes are in the chat now (Desk notes too); an old ?tab=notes link opens the chat.
  const effectiveTab: Tab = tab === "notes" ? "chat" : tab;

  return (
    <section aria-label={`Conversation with ${contact.contactName}`} className="flex-1 min-w-0 min-h-0 flex flex-col bg-surface">
      <RecordHeader contact={contact} record={record} showBack={drill} onBack={closeRecord} menuGroups={menuGroups} onToggleDetails={toggleDetails} detailsToggleVisible
        context={<ContextLine contact={contact} crm={crmPrimary} reach={contact.contactInfo.phone || contact.contactInfo.email || contact.contactInfo.company} onStage={crmPrimary?.doctype === "Opportunity" ? () => setTab("details") : undefined} />} />
      {contact.closure && <div className="shrink-0 flex items-center gap-2 px-3 h-8 text-xs bg-surface-sunken border-b border-border min-w-0"><span className="font-medium text-ink-1">Closed · {contact.closure.outcome}</span>{contact.closure.reason && <span className="text-ink-2 truncate">— {contact.closure.reason}</span>}<span className="text-ink-3 truncate ml-auto">{contact.closure.by}{contact.closure.at ? ` · ${contact.closure.at.slice(0, 16)}` : ""}</span></div>}
      {/* Excom AI (HLD-007 §15.5): an agent handles it, or it is with a person. */}
      <AgentStrip contact={contact} onChanged={refreshThreads} />
      <SegmentedControl<Tab> ariaLabel="Record sections" className="px-2 border-b border-border bg-surface" value={effectiveTab} onChange={setTab} segments={segments} />

      {effectiveTab === "chat" && (
        <>
          {(contact.threads?.length ?? 0) === 0 && !archived ? (
            <NoConversationYet contact={contact} record={record} />
          ) : (
          <MessageFeed
            contact={contact}
            messages={messages}
            isLoading={isLoading}
            refresh={refresh}
            optimistic={optimistic}
            onReply={(m) => setReplyingTo(m)}
            onReplyEmail={onReplyEmail}
            channelFilter={channelFilter}
            setChannelFilter={setChannelFilter}
            viaThreadId={via?.id || null}
            error={feedError}
            failedThreads={failedThreads}
            canLoadOlder={canLoadOlder}
            loadOlder={loadOlder}
            loadingOlder={loadingOlder}
            isDragging={fileUpload.isDragging}
            dragHandlers={{ onDragOver: fileUpload.handleDragOver, onDragLeave: fileUpload.handleDragLeave, onDrop: fileUpload.handleDrop }}
          />
          )}
          {/* An AI agent's open proposals on this conversation, at its foot. */}
          <AgentProposals contact={contact} />
          {/* Above the composer, not over it: the agent takes notes and keeps typing mid-call. */}
          <ActiveCallCard threadIds={threadIds} />
          {((contact.threads?.length ?? 0) > 0 || archived) && (
          <Composer contact={contact} via={via} setVia={setVia} prefill={pendingText} onPrefillConsumed={() => setPendingText(null)} replyingTo={replyingTo} clearReply={() => setReplyingTo(null)} emailDraft={emailDraft} setEmailDraft={setEmailDraft} onSent={onSent} onOptimistic={onOptimistic} fileUpload={fileUpload} />
          )}
        </>
      )}
      {effectiveTab === "tasks" && <div className="flex-1 min-h-0"><TasksTab record={record} /></div>}
      {effectiveTab === "activity" && <div className="flex-1 min-h-0 overflow-y-auto"><ActivityTab record={record} threadIds={threadIds} messages={messages} /></div>}
      {effectiveTab === "details" && <div className="flex-1 min-h-0"><DetailsTab refr={crmPrimary ? { doctype: crmPrimary.doctype, name: crmPrimary.name } : null} onChanged={refreshCrm} /></div>}
      {effectiveTab === "ai" && <div className="flex-1 min-h-0"><AIAssistantDrawer isOpen onClose={() => setTab("chat")} contactName={contact.contactName} threadId={via?.id || contact.activeAccountId} embedded onUseSuggestion={(t) => { setTab("chat"); setPendingText(t); }} /></div>}

      <CloseDialog open={closeOpen} onClose={() => setCloseOpen(false)} contact={contact} crm={crmPrimary ? { doctype: crmPrimary.doctype, name: crmPrimary.name } : null} onDone={() => { closeRecord(); refreshThreads(); }} />

      <TransferDialog open={transferOpen} onOpenChange={setTransferOpen} threadIds={threadIds} onDone={refreshThreads} />
      <Modal open={classifyOpen} onOpenChange={setClassifyOpen} title="Classify lead" description="Sets customer_type; pipelines and gates follow the type."
        footer={<><Button variant="ghost" onClick={() => setClassifyOpen(false)}>Cancel</Button><Button variant="primary" disabled={!classifyType} onClick={async () => { if (crmPrimary) await crm.classifyLead(crmPrimary.name, classifyType); setClassifyOpen(false); }}>Classify</Button></>}>
        <div className="grid gap-2 [grid-template-columns:repeat(2,minmax(0,1fr))]">
          {crmOpts.customer_types.map((t) => <button key={t} type="button" onClick={() => setClassifyType(t)} className={`h-10 rounded-md border text-sm ${classifyType === t ? "border-crayon-blue-base bg-crayon-blue-tint text-crayon-blue-text" : "border-border text-ink-2 hover:bg-surface-hover"}`}>{t}</button>)}
        </div>
      </Modal>
      <Modal open={tagsOpen} onOpenChange={setTagsOpen} title="Tags" description="Tags apply to the active reply-via thread.">
        <TagManager threadId={via?.id || contact.activeAccountId} inline onChanged={refreshThreads} />
      </Modal>
    </section>
  );
}


/**
 * A lead / contact with no chat yet: the same window, in the sand colour every empty chat has, with the
 * notes about them (from Desk too) and the one thing to do next, start the conversation.
 */
function NoConversationYet({ contact, record }: { contact: UnifiedContact; record: ReturnType<typeof useRecordRef>["record"] }) {
  const { setNewOpen, setNewPrefill } = useInbox();
  const how = `${contact.contactInfo.phone ? "WhatsApp starts with a ready (approved) message; " : ""}${contact.contactInfo.email ? "email can be written directly." : ""}`;
  return (
    <div className="flex-1 min-h-0 flex flex-col bg-crayon-sand-tint" data-empty-chat="1">
      <div className="shrink-0 flex items-center gap-3 px-3 py-2.5 border-b border-border min-w-0">
        <MessageSquarePlus className="size-5 text-crayon-sand-text shrink-0" />
        <div className="flex-1 min-w-0">
          <p className="text-sm font-medium text-crayon-sand-text">No chat yet with {contact.contactName}</p>
          {how && <p className="text-xs text-ink-3 truncate">{how}</p>}
        </div>
        <Button size="sm" variant="primary" onClick={() => { setNewPrefill({ name: contact.id, display_name: contact.contactName, primary_phone: contact.contactInfo.phone || "", primary_email: contact.contactInfo.email || "", primary_whatsapp: contact.contactInfo.phone || "" }); setNewOpen(true); }}><MessageSquarePlus />Start chat</Button>
      </div>
      <div className="flex-1 min-h-0 bg-surface"><NotesTab record={record} identityId={contact.id} /></div>
    </div>
  );
}
