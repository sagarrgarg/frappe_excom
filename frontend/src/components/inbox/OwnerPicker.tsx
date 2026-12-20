import { ChevronDown, UserRound } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { useFrappeGetCall } from "@/lib/api";
import { Menu, menuItemClass } from "../primitives";
import { useInbox } from "../shell/InboxProvider";
import { isManager } from "../../lib/ui-flag";
import { cn } from "../ui/utils";

interface Owner { user: string; name: string; leads: number }

/** The label for an owner filter value. */
export function ownerLabel(owner: string, me: string, owners: Owner[]): string {
  if (!owner) return "Everyone's leads";
  if (owner === "__none__") return "Leads with no owner";
  if (owner === me) return "My leads";
  return `${owners.find((o) => o.user === owner)?.name || owner}'s leads`;
}

/**
 * Whose leads: the Lead's owner, not who the chat is assigned to. A manager picks any salesperson (with how
 * many open leads each has) or "no owner"; anyone can narrow the Inbox to their own leads.
 */
export function OwnerPicker() {
  const { filters, setFilters } = useInbox();
  const navigate = useNavigate();
  const manager = isManager();
  const me: string = (window as any).frappe?.boot?.user?.name || "";
  const { data } = useFrappeGetCall<{ message: Owner[] }>(manager ? "excom.excom.api.record.lead_owners" : null, undefined, manager ? "lead-owners" : null, { revalidateOnFocus: false });
  const owners = data?.message ?? [];
  const set = (owner: string) => setFilters({ ...filters, owner });
  const item = (value: string, label: string, count?: number) => (
    <Menu.Item key={value || "all"} className={cn(menuItemClass, filters.owner === value && "bg-surface-active")} onSelect={() => set(value)}>
      <span className="flex-1 truncate">{label}</span>
      {count !== undefined && <span className="text-xs text-ink-3 tabular-nums">{count}</span>}
    </Menu.Item>
  );
  return (
    <Menu.Root modal={false}>
      <Menu.Trigger asChild>
        <button type="button" aria-label="Whose leads" title="Whose leads: the lead's owner"
          className={cn("flex items-center gap-1 h-7 px-1.5 rounded text-sm hover:bg-surface-hover min-w-0", filters.owner ? "text-crayon-blue-text font-medium" : "text-ink-2")}>
          <UserRound className="size-3.5 shrink-0" />
          <span className="truncate">{ownerLabel(filters.owner, me, owners)}</span>
          <ChevronDown className="size-4 text-ink-3 shrink-0" />
        </button>
      </Menu.Trigger>
      <Menu.Portal>
        <Menu.Content align="start" sideOffset={4} collisionPadding={8} className="z-50 min-w-[220px] max-w-[min(92vw,300px)] max-h-[min(70vh,var(--radix-dropdown-menu-content-available-height))] overflow-y-auto rounded-lg border border-border bg-surface p-1 shadow-ex">
          {item("", "Everyone's leads")}
          {item(me, "My leads", owners.find((o) => o.user === me)?.leads)}
          {manager && item("__none__", "Leads with no owner")}
          {manager && owners.length > 0 && <Menu.Separator className="my-1 h-px bg-border" />}
          {manager && owners.filter((o) => o.user !== me).map((o) => item(o.user, o.name, o.leads))}
          <Menu.Separator className="my-1 h-px bg-border" />
          <Menu.Item className={cn(menuItemClass, "text-ink-3")} onSelect={() => navigate("/intake")}>Leads table (bulk changes)</Menu.Item>
        </Menu.Content>
      </Menu.Portal>
    </Menu.Root>
  );
}
