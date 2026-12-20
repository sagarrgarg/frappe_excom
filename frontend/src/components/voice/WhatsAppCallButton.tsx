import { useFrappeEventListener, useFrappePostCall } from "frappe-react-sdk";
import { Clock, Loader2, PhoneCall, PhoneIncoming, PhoneOff } from "lucide-react";
import { toast } from "sonner";
import { useFrappeGetCall } from "@/lib/api";
import { cn } from "../ui/utils";
import { toastError } from "../ErrorDialog";
import { Button } from "../primitives";
import type { ButtonProps } from "../primitives/Button";
import type { ExcomThread } from "../../types";
import { useSoftphoneContext } from "./SoftphoneProvider";
import { CALL_LOOK, type CallState } from "./callLook";

/** What api.whatsapp_calling.permission returns for one WhatsApp conversation. */
interface CallPermission {
  available: boolean;
  state?: CallState;
  say?: string;
  window_open?: boolean;
  can_call?: boolean;
  can_request?: boolean;
}

const DEFAULT_BUTTON_BODY = "Tap below to call us on WhatsApp. Calls to us are free.";

/**
 * One WhatsApp call button. The salesperson only presses it:
 *  - green: they allow calls, it calls;
 *  - no permission yet: it sends WhatsApp's permission request and turns amber;
 *  - amber: asked, waiting for them to tap Allow (it turns green by itself when they do);
 *  - red: they declined; pressing asks again when WhatsApp allows, or offers a "Call us" button;
 *  - grey: calling cannot work on this number or now, and pressing says why.
 * Renders nothing unless the conversation is on a WhatsApp number this agent takes calls on.
 */
export function WhatsAppCallButton({
  threads,
  displayName,
  size = "md",
  label,
}: {
  threads?: ExcomThread[];
  displayName: string;
  size?: ButtonProps["size"];
  label?: string;
}) {
  const api = useSoftphoneContext();
  const lines = api?.whatsappLines ?? [];
  const thread = (threads ?? []).find((t) => t.channel === "whatsapp" && lines.some((l) => l.account === t.account));
  const { data, mutate } = useFrappeGetCall<{ message: CallPermission }>(
    thread ? "excom.excom.api.whatsapp_calling.permission" : null,
    thread ? { thread: thread.name } : undefined,
    thread ? `wa-call-permission:${thread.name}` : null,
    // Not on every focus: a read may ask Meta. While waiting for their answer, look again every 30 s.
    {
      revalidateOnFocus: false,
      dedupingInterval: 20_000,
      refreshInterval: (d?: { message: CallPermission }) => (d?.message?.state === "waiting" ? 30_000 : 0),
    },
  );
  // The person tapped Allow or Decline: the server says so and the button changes colour at once.
  useFrappeEventListener("excom:wa_call_permission", (e: { thread?: string }) => {
    if (thread && e?.thread === thread.name) void mutate();
  });
  const { call: askPermission, loading: asking } = useFrappePostCall("excom.excom.api.whatsapp_calling.request_permission");
  const { call: sendButton } = useFrappePostCall("excom.excom.api.whatsapp_calling.send_call_button");
  const { call: recheck, loading: checking } = useFrappePostCall("excom.excom.api.whatsapp_calling.permission");
  if (!api || !thread) return null;
  const perm = data?.message;
  const state: CallState = perm?.state ?? "ask";
  const look = CALL_LOOK[state];
  const busy = api.state.call.phase !== "none";

  const ask = async () => {
    try {
      await askPermission({ thread: thread.name });
      toast.success(`Asked ${displayName} for permission to call`, { description: "The button turns green when they tap Allow." });
    } catch (e) {
      toastError(e, "The permission request was not sent");
    }
    void mutate();
  };
  const offerCallUs = async () => {
    try {
      await sendButton({ thread: thread.name, body: DEFAULT_BUTTON_BODY, display_text: "Call us" });
      toast.success("Sent them a 'Call us' button", { description: "They can call you from it; free for both." });
    } catch (e) {
      toastError(e, "The 'Call us' button was not sent");
    }
  };
  const press = async () => {
    if (state === "allowed") {
      api.callWhatsApp(thread.name, thread.account, displayName);
      return;
    }
    if (state === "ask") return ask();
    if (state === "rejected" && perm?.can_request) {
      if (window.confirm(`${displayName} declined calls before. Ask again?`)) await ask();
      return;
    }
    // Grey, amber or red with nothing to send: look again (it may have changed), then say where it stands.
    let now = perm;
    try {
      const r = (await recheck({ thread: thread.name, refresh: 1 })) as { message: CallPermission };
      now = r.message;
      void mutate({ message: now }, { revalidate: false });
    } catch {
      /* say what is known */
    }
    if (now?.state === "allowed") {
      api.callWhatsApp(thread.name, thread.account, displayName);
      return;
    }
    const canOffer = now?.window_open && (now?.state === "rejected" || now?.state === "cannot_ask");
    toast.message(now?.say || "WhatsApp calling is not possible now.", {
      action: canOffer ? { label: "Send 'Call us' button", onClick: () => void offerCallUs() } : undefined,
    });
  };
  const working = asking || checking;
  const Icon = working ? Loader2 : look.icon === "wait" ? Clock : look.icon === "off" ? PhoneOff : look.icon === "ask" ? PhoneIncoming : PhoneCall;
  return (
    <Button
      variant="default"
      size={size}
      disabled={busy || working}
      onClick={() => void press()}
      className={look.cls}
      title={perm?.say || "WhatsApp call"}
      aria-label={`${look.label}${perm?.say ? `: ${perm.say}` : ""}`}
      data-state={state}
    >
      <Icon className={cn("size-4", working && "animate-spin", state === "ask" && "text-crayon-green-text")} />
      {label ?? look.label}
    </Button>
  );
}
