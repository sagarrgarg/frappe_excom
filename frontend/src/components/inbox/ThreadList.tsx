import { LeadMatches } from "./LeadMatches";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useFrappePostCall } from "frappe-react-sdk";
import { toast } from "sonner";
import { Inbox as InboxIcon, Loader2, PanelLeftClose, MailMinus } from "lucide-react";
import { useWorklist } from "../../hooks/useWorklist";
import { SearchBar } from "./SearchBar";
import { ViewList } from "./ViewList";
import { ThreadRow, type RowActions } from "./ThreadRow";
import { EmptyState, Button } from "../primitives";
import { useInbox } from "../shell/InboxProvider";
import { useInboxMeta } from "../../hooks/useInboxMeta";
import { folderMeta } from "../../lib/mailFolders";
import { useHotkeys } from "../../lib/hotkeys";
import { hasRole } from "../../lib/ui-flag";
import type { UnifiedContact } from "../../types";
import { cn } from "../ui/utils";
import { toastError } from "../ErrorDialog";

/**
 * List column (UX-001 §3.4). Search → view → rows. j/k move focus, ⏎ opens, e archives, a assigns.
 * Swipe-to-archive on touch (left swipe past 96px).
 */
export function ThreadList({ className }: { className?: string }) {
  const { contacts, isLoading, refresh, selectedId, openRecord, closeRecord, coarse, setNewOpen, listError, toggleList, bp, viewId, setView, filters } = useInbox();
  const { teams } = useInboxMeta();
  const noTeam = teams.length === 0 && !hasRole("Excom Admin") && !hasRole("System Manager");
  const listRef = useRef<HTMLDivElement>(null);
  const [cursor, setCursor] = useState<number>(-1);

  const { call: spamCall } = useFrappePostCall("excom.excom.api.chat.mark_spam");
  const { call: archiveCall } = useFrappePostCall("excom.excom.api.chat.archive_thread");
  const { call: unarchiveCall } = useFrappePostCall("excom.excom.api.chat.unarchive_thread");
  const { call: deleteCall } = useFrappePostCall("excom.excom.api.chat.delete_thread");
  const { call: markReadCall } = useFrappePostCall("excom.excom.api.chat.mark_read");
  const { call: markUnreadCall } = useFrappePostCall("excom.excom.api.chat.mark_unread");
  const { call: assignCall } = useFrappePostCall("excom.excom.api.chat.assign_thread");
  const { call: laneCall } = useFrappePostCall("excom.excom.api.chat.set_inbox_lane");
  const { call: trashCall } = useFrappePostCall("excom.excom.api.chat.trash_thread");
  const { call: restoreCall } = useFrappePostCall("excom.excom.api.chat.restore_thread");
  const { call: notSpamCall } = useFrappePostCall("excom.excom.api.chat.not_spam");
  const folder = filters.folder && filters.folder !== "inbox" ? filters.folder : "";
  const { worklist, refresh: refreshWorklist } = useWorklist();
  const isSystemManager = hasRole("System Manager");

  const forEachThread = useCallback(async (c: UnifiedContact, fn: (id: string) => Promise<unknown>) => {
    await Promise.all(c.allAccounts.map((a) => fn(a.id)));
  }, []);

  const actions: RowActions = useMemo(() => ({
    archive: async (c) => {
      try {
        await forEachThread(c, (id) => archiveCall({ thread_id: id }));
        if (selectedId === c.id) closeRecord();
        refresh();
        toast.success(`Archived ${c.contactName}`, { duration: 6000, action: { label: "Undo", onClick: async () => { try { await forEachThread(c, (id) => unarchiveCall({ thread_id: id })); refresh(); toast.success("Restored"); } catch (err) { toastError(err, "Could not restore"); } } } });
      } catch (err) { toastError(err, "Failed to archive"); }
    },
    unarchive: async (c) => {
      try { await forEachThread(c, (id) => unarchiveCall({ thread_id: id })); toast.success("Reopened — back in the inbox"); refresh(); }
      catch (err) { toastError(err, "Failed to unarchive"); }
    },
    assignToMe: async (c) => {
      try { await forEachThread(c, (id) => assignCall({ thread_id: id })); toast.success("Assigned to you"); refresh(); }
      catch (err) { toastError(err, "Failed to assign"); }
    },
    toggleRead: async (c) => {
      const unread = c.totalUnreadCount > 0;
      try { await forEachThread(c, (id) => (unread ? markReadCall({ thread_id: id }) : markUnreadCall({ thread_id: id }))); refresh(); }
      catch (err) { toastError(err, "Failed to update"); }
    },
    snooze: async (c) => {
      try { await forEachThread(c, (id) => markUnreadCall({ thread_id: id })); toast.success("Marked unread — it will stay in Unread until you open it"); refresh(); }
      catch (err) { toastError(err, "Failed"); }
    },
    spam: async (c) => {
      try { await forEachThread(c, (id) => spamCall({ thread_id: id })); toast.success("Marked as spam"); if (selectedId === c.id) closeRecord(); refresh(); }
      catch (err) { toastError(err, "Failed to mark spam"); }
    },
    del: async (c) => {
      try { await forEachThread(c, (id) => deleteCall({ thread_id: id })); toast.success("Deleted"); if (selectedId === c.id) closeRecord(); refresh(); }
      catch (err) { toastError(err, "Failed to delete"); }
    },
    lane: async (c, lane) => {
      const ids = c.allAccounts.map((a) => a.id);
      try {
        await laneCall({ thread_ids: JSON.stringify(ids), lane });
        if (selectedId === c.id) closeRecord();
        refresh(); refreshWorklist();
        toast.success(lane === "Other" ? `${c.contactName} moved to Other` : `${c.contactName} moved to the inbox`, {
          duration: 6000,
          action: { label: "Undo", onClick: async () => { try { await laneCall({ thread_ids: JSON.stringify(ids), lane: lane === "Other" ? "" : "Other" }); refresh(); refreshWorklist(); } catch (err) { toastError(err, "Could not undo"); } } },
        });
      } catch (err) { toastError(err, "Could not move it"); }
    },
    trash: async (c) => {
      const mail = c.allAccounts.filter((a) => a.channel === "email");
      try {
        await Promise.all(mail.map((a) => trashCall({ thread_id: a.id })));
        if (selectedId === c.id) closeRecord();
        refresh();
        toast.success(`Moved ${c.contactName} to Trash`, { duration: 6000, action: { label: "Undo", onClick: async () => { try { await Promise.all(mail.map((a) => restoreCall({ thread_id: a.id }))); refresh(); } catch (err) { toastError(err, "Could not undo"); } } } });
      } catch (err) { toastError(err, "Could not delete"); }
    },
    restore: async (c) => {
      try { await Promise.all(c.allAccounts.filter((a) => a.channel === "email").map((a) => restoreCall({ thread_id: a.id }))); toast.success("Restored to the inbox"); if (selectedId === c.id) closeRecord(); refresh(); }
      catch (err) { toastError(err, "Could not restore"); }
    },
    notSpam: async (c) => {
      try { await forEachThread(c, (id) => notSpamCall({ thread_id: id })); toast.success("Not spam — back in the inbox"); if (selectedId === c.id) closeRecord(); refresh(); }
      catch (err) { toastError(err, "Could not move it"); }
    },
    copy: (c) => {
      const text = c.contactInfo.phone || c.contactInfo.email || c.contactName;
      navigator.clipboard?.writeText(text).then(() => toast.success("Copied")).catch(() => {});
    },
  }), [archiveCall, unarchiveCall, assignCall, markReadCall, markUnreadCall, spamCall, deleteCall, laneCall, trashCall, restoreCall, notSpamCall, forEachThread, refresh, refreshWorklist, selectedId, closeRecord]);

  // Keep the keyboard cursor on the selected row.
  useEffect(() => {
    const idx = contacts.findIndex((c) => c.id === selectedId);
    if (idx >= 0) setCursor(idx);
  }, [selectedId, contacts]);

  useEffect(() => {
    if (cursor < 0) return;
    const el = listRef.current?.querySelector<HTMLElement>(`[data-thread-row][data-id="${CSS.escape(contacts[cursor]?.id || "")}"]`);
    el?.scrollIntoView({ block: "nearest" });
  }, [cursor, contacts]);

  useHotkeys(
    {
      j: () => setCursor((i) => Math.min(contacts.length - 1, i + 1)),
      k: () => setCursor((i) => Math.max(0, i - 1)),
      ArrowDown: () => setCursor((i) => Math.min(contacts.length - 1, i + 1)),
      ArrowUp: () => setCursor((i) => Math.max(0, i - 1)),
      Enter: () => { const c = contacts[cursor]; if (c) openRecord(c.id); },
      e: () => { const c = contacts[cursor]; if (!c) return; if (c.threads?.[0]?.status === "Closed") actions.unarchive(c); else actions.archive(c); },
      a: () => { const c = contacts[cursor]; if (c) actions.assignToMe(c); },
    },
    [contacts, cursor, actions, openRecord]
  );

  // Touch: swipe left to archive
  const touch = useRef<{ x: number; id: string } | null>(null);

  return (
    <section aria-label="Conversations" className={cn("flex flex-col min-h-0 min-w-0 bg-surface-sunken", className)}>
      <div className="flex items-stretch min-w-0">
        <div className="flex-1 min-w-0"><SearchBar /></div>
        {bp !== "phone" && bp !== "tablet" && <button type="button" onClick={toggleList} title="Hide conversations" aria-label="Hide conversations" className="w-7 shrink-0 border-b border-border text-ink-3 hover:text-ink-1 flex items-center justify-center"><PanelLeftClose className="size-4" /></button>}
      </div>
      <ViewList />
      {/* Outlook's line: what went to Other is said once, quietly, never mixed into the list. */}
      {filters.lane !== "other" && !filters.q && !folder && worklist.other_lane?.threads > 0 && viewId !== "archived" && (
        <button type="button" onClick={() => setView("other")} className="shrink-0 flex items-center gap-1.5 px-3 h-8 text-xs text-ink-3 hover:text-ink-1 border-b border-border bg-surface min-w-0" title="Newsletters, notifications and automated mail">
          <MailMinus className="size-3.5 shrink-0" /><span className="truncate">{worklist.other_lane.threads} unread in Other</span>
        </button>
      )}
      <div
        ref={listRef}
        className="flex-1 min-h-0 overflow-y-auto overscroll-contain bg-surface"
        onTouchStart={(e) => { const row = (e.target as HTMLElement).closest<HTMLElement>("[data-thread-row]"); if (row) touch.current = { x: e.touches[0].clientX, id: row.dataset.id || "" }; }}
        onTouchEnd={(e) => {
          if (!touch.current) return;
          const dx = e.changedTouches[0].clientX - touch.current.x;
          const c = contacts.find((x) => x.id === touch.current!.id);
          touch.current = null;
          if (c && dx < -96 && !folder) actions.archive(c);
          if (c && dx > 96) actions.toggleRead(c);
        }}
      >
        {isLoading && contacts.length === 0 ? (
          <div className="flex items-center justify-center py-12 text-ink-3"><Loader2 className="size-5 animate-spin" /></div>
        ) : contacts.length === 0 && noTeam ? (
          <EmptyState icon={<InboxIcon />} title="You are not in a team yet" hint="Conversations are shared by team. Ask a manager to add you in Admin → Teams; members of General also see unassigned chats." />
        ) : contacts.length === 0 && listError ? (
          <EmptyState icon={<InboxIcon />} title="Couldn't load conversations" hint={listError} action={<Button size="sm" variant="primary" onClick={() => refresh()}>Retry</Button>} />
        ) : contacts.length === 0 && folder ? (
          <EmptyState icon={(() => { const F = folderMeta(folder).icon; return <F />; })()} title={folderMeta(folder).empty} hint={filters.q || viewId !== "all" ? "A view or search is narrowing this folder." : undefined} />
        ) : contacts.length === 0 && filters.q ? (
          <p className="px-3 py-3 text-xs text-ink-3">No chats match “{filters.q}”.</p>
        ) : contacts.length === 0 ? (
          <EmptyState icon={<InboxIcon />} title="Nothing here" hint="Try another view, clear filters, or start a conversation." action={<Button size="sm" variant="primary" onClick={() => setNewOpen(true)}>New conversation</Button>} />
        ) : (
          contacts.map((c, i) => (
            <div key={c.id} className={cn(i === cursor && c.id !== selectedId && "ring-1 ring-inset ring-crayon-blue-base/50")}>
              <ThreadRow c={c} selected={c.id === selectedId} onOpen={() => openRecord(c.id)} actions={actions} coarse={coarse} isSystemManager={isSystemManager} folder={folder} />
            </div>
          ))
        )}
        {/* Every lead is in the Inbox: a search also lists the leads it found, chat or not. */}
        {!folder && <LeadMatches q={filters.q || ""} owner={filters.owner} shown={new Set(contacts.map((c) => c.id))} />}
      </div>
    </section>
  );
}
