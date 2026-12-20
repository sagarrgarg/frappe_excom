import { ChevronDown, Lock, Clock, Phone } from "lucide-react";
import { Menu, menuItemClass, Chip } from "../primitives";
import { channelMeta, CHANNEL_ORDER } from "../../lib/channels";
import { formatRemaining, type WindowInfo } from "../../hooks/useWindowStatus";
import { cn } from "../ui/utils";
import type { Account } from "../../types";

interface Props {
  accounts: Account[];
  value: Account | null;
  onChange: (a: Account) => void;
  window: WindowInfo | null;
  optedOut?: boolean;
  onCall?: () => void;
  /** Inside the composer row: channel icon only, and state only when it is out of the ordinary. */
  compact?: boolean;
}

/**
 * `Reply via ▾` (UX-001 §6.2) — the one control that replaces the channel tabs, the account selector
 * and the "viewing & replying via" banner. Shows channel + sending account with state inline.
 */
export function ReplyVia({ accounts, value, onChange, window: win, optedOut, onCall, compact = false }: Props) {
  const ch = value ? channelMeta(value.channel) : null;
  const grouped = CHANNEL_ORDER.concat(accounts.map((a) => a.channel).filter((c) => !CHANNEL_ORDER.includes(c)))
    .filter((c, i, arr) => arr.indexOf(c) === i)
    .map((c) => ({ channel: c, list: accounts.filter((a) => a.channel === c) }))
    .filter((g) => g.list.length);

  const state = (() => {
    if (!value) return null;
    if (!value.hasAccess) return <Chip size="sm" accent="neutral" icon={<Lock />} label="No access" />;
    if (optedOut) return <Chip size="sm" accent="rose" label="Opted out" />;
    // In the composer the placeholder and the Template button already say the session is closed, and
    // an open window is the normal case; only one about to close is worth a word.
    if (compact && win && win.window_open && win.hours_remaining >= 3) return null;
    if (compact && value.channel === "whatsapp" && win && !win.window_open) return null;
    if (value.channel === "whatsapp" && win) {
      return win.window_open
        ? <span className="inline-flex items-center gap-1 text-xs text-ink-3 tabular-nums"><Clock className="size-3.5" />window {formatRemaining(win.hours_remaining)}</span>
        : <Chip size="sm" accent="amber" label="Ready message needed" title="They haven't written in 24 hours: WhatsApp allows only a ready (approved) message until they reply." />;
    }
    if ((value.channel === "instagram" || value.channel === "messenger") && win) {
      return win.window_open
        ? <span className="inline-flex items-center gap-1 text-xs text-ink-3 tabular-nums"><Clock className="size-3.5" />window {formatRemaining(win.hours_remaining)}</span>
        : win.human_agent_ok
          ? <Chip size="sm" accent="amber" label="Human-agent reply" title="Outside 24h; the reply goes with the HUMAN_AGENT tag (7-day limit)." />
          : <Chip size="sm" accent="rose" label="Window closed" title="Meta allows replies only within 24h of the customer's last message." />;
    }
    return null;
  })();

  return (
    <div className="flex items-center gap-2 min-w-0">
      <Menu.Root modal={false}>
        <Menu.Trigger asChild data-detail={value ? `${ch ? ch.label : "Reply via"} · ${value.name} | ${value.identifier || "no number / address on this account"} | Hold Ctrl and click the number in the menu to copy` : undefined}>
          <button
            type="button"
            className={cn("inline-flex items-center gap-1.5 rounded-md text-sm font-medium text-ink-1 hover:bg-surface-hover min-w-0 max-w-full", compact ? "h-9 px-1.5" : "h-7 pl-1.5 pr-1", ch && `border border-transparent`)}
            title={value ? `Replying via ${ch ? ch.label : ""} · ${value.name}${value.identifier && value.identifier !== value.name ? ` (${value.identifier})` : ""} — click to change` : "Choose channel and sending account"}
            aria-label={value ? `Reply via ${ch ? ch.label : ""} ${value.name}` : "Reply via"}
          >
            {ch && <ch.icon className={cn(compact ? "size-5" : "size-4", "shrink-0", `text-crayon-${ch.accent}-base`)} />}
            {!compact && <span className="truncate">{ch ? ch.label : "Reply via"}</span>}
            {!compact && value && <span className="text-ink-3 truncate hidden tablet:inline">· {value.name}{value.identifier && value.identifier !== value.name ? ` (${value.identifier})` : ""}</span>}
            <ChevronDown className={cn("text-ink-3 shrink-0", compact ? "size-3.5 -ml-1" : "size-4")} />
          </button>
        </Menu.Trigger>
        <Menu.Portal>
          <Menu.Content align="start" side="top" sideOffset={6} className="z-50 min-w-[260px] max-w-[min(92vw,420px)] rounded-lg border border-border bg-surface p-1 shadow-ex">
            {grouped.map((g, gi) => {
              const m = channelMeta(g.channel);
              return (
                <div key={g.channel}>
                  {gi > 0 && <Menu.Separator className="my-1 h-px bg-border" />}
                  <Menu.Label className="px-2 py-1 text-xs text-ink-3 flex items-center gap-1.5"><m.icon className={`size-3.5 text-crayon-${m.accent}-base`} />{m.label}</Menu.Label>
                  {g.list.map((a) => (
                    <Menu.Item key={a.id} disabled={!a.hasAccess} onSelect={() => onChange(a)} className={cn(menuItemClass, value?.id === a.id && "bg-surface-active")}>
                      <span className="truncate flex-1">{a.name}</span>
                      <span className="text-xs text-ink-3 truncate max-w-[45%]" title="Click to copy" onClick={(e) => { if (e.ctrlKey || e.metaKey) { e.preventDefault(); e.stopPropagation(); navigator.clipboard?.writeText(a.identifier || ""); } }}>{a.identifier}</span>
                      {!a.hasAccess && <Lock className="size-3.5" />}
                    </Menu.Item>
                  ))}
                </div>
              );
            })}
            {onCall && (
              <>
                <Menu.Separator className="my-1 h-px bg-border" />
                <Menu.Item className={menuItemClass} onSelect={onCall}><Phone />Call <span className="text-xs text-ink-3 ml-auto">Phase C</span></Menu.Item>
              </>
            )}
          </Menu.Content>
        </Menu.Portal>
      </Menu.Root>
      {state && <div className="min-w-0 truncate">{state}</div>}
    </div>
  );
}
