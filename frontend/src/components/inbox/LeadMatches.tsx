import { useFrappePostCall } from "frappe-react-sdk";
import { Loader2, UserRound } from "lucide-react";
import { useFrappeGetCall } from "@/lib/api";
import { Avatar, Chip } from "../primitives";
import { toastError } from "../ErrorDialog";
import { useInbox } from "../shell/InboxProvider";

/** A lead the Inbox search found (api.record.search_leads). */
export interface LeadMatch {
  lead: string;
  title: string;
  company: string;
  phone: string;
  email: string;
  status: string;
  lead_owner: string;
  lead_owner_name: string;
  omni_identity: string | null;
  has_chat: boolean;
}

/**
 * Under the chats a search found: the leads it found that are not in the list, chat or not. Every lead is
 * reachable from the Inbox. A lead with no chat yet has the sand colour used for every empty chat.
 */
export function LeadMatches({ q, owner = "", shown }: { q: string; owner?: string; shown: Set<string> }) {
  const { openRecord } = useInbox();
  const term = q.trim();
  const on = term.length >= 2 || Boolean(owner);
  const { data, isLoading } = useFrappeGetCall<{ message: LeadMatch[] }>(
    on ? "excom.excom.api.record.search_leads" : null,
    on ? { q: term, owner, limit: owner && !term ? 100 : 20 } : undefined,
    on ? `lead-search:${term}:${owner}` : null,
    { revalidateOnFocus: false, dedupingInterval: 10_000 },
  );
  const { call: openLead, loading: opening } = useFrappePostCall("excom.excom.api.record.open_lead");
  if (!on) return null;
  // Filtered by owner without a search: their chats are listed above, so here only the leads with no chat.
  const rows = (data?.message ?? []).filter((r) => (!r.omni_identity || !shown.has(r.omni_identity)) && (term || !r.has_chat));
  if (!rows.length && !isLoading) return null;
  const open = async (r: LeadMatch) => {
    try {
      const oi = r.omni_identity || ((await openLead({ lead: r.lead })) as { message: string }).message;
      if (oi) openRecord(oi);
    } catch (e) {
      toastError(e, "Could not open the lead");
    }
  };
  return (
    <div aria-label="Leads" className="border-t border-border">
      <div className="flex items-center gap-1.5 px-3 h-8 text-xs text-ink-3 bg-surface-sunken">
        <UserRound className="size-3.5" />
        <span className="flex-1">{term ? "Leads" : `Leads with no chat yet${rows.length >= 100 ? " (latest 100)" : ""}`}</span>
        {(isLoading || opening) && <Loader2 className="size-3.5 animate-spin" />}
      </div>
      {rows.map((r) => (
        <button key={r.lead} type="button" onClick={() => void open(r)} data-empty-chat={r.has_chat ? undefined : "1"}
          className={`w-full flex items-center gap-2.5 px-3 py-2 border-b border-border text-left min-w-0 hover:brightness-95 ${r.has_chat ? "bg-surface" : "bg-crayon-sand-tint"}`}>
          <Avatar name={r.title} size={32} />
          <span className="flex-1 min-w-0">
            <span className="flex items-center gap-2 min-w-0">
              <span className="truncate text-sm font-medium text-ink-1">{r.title}</span>
              <Chip size="sm" accent={r.has_chat ? "neutral" : "sand"} label={r.has_chat ? "Chat" : "No chat yet"} />
            </span>
            <span className="block truncate text-xs text-ink-3">
              {[r.status, r.lead_owner_name || "No owner", r.company && r.company !== r.title ? r.company : "", r.phone || r.email].filter(Boolean).join(" · ")}
            </span>
          </span>
        </button>
      ))}
    </div>
  );
}
