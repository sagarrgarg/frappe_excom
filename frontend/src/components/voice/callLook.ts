// The one WhatsApp call button's states and looks; plain data, so it is testable without the app.

/** The button's state, decided on the server (channels/voice/whatsapp_calling.button_state). */
export type CallState = "off" | "allowed" | "limit" | "rejected" | "waiting" | "ask" | "cannot_ask";

/** Colour and words per state: green to call, amber while waiting, red when they said no, grey when it cannot work. */
export const CALL_LOOK: Record<CallState, { label: string; cls: string; icon: "call" | "wait" | "off" | "ask" }> = {
  allowed: { label: "WhatsApp call", cls: "!bg-crayon-green-tint !text-crayon-green-text !border-crayon-green-base/50", icon: "call" },
  ask: { label: "WhatsApp call", cls: "", icon: "ask" },
  waiting: { label: "Waiting for OK", cls: "!bg-crayon-amber-tint !text-crayon-amber-text !border-crayon-amber-base/50", icon: "wait" },
  limit: { label: "Calls used up", cls: "!bg-crayon-amber-tint !text-crayon-amber-text !border-crayon-amber-base/50", icon: "wait" },
  rejected: { label: "Declined calls", cls: "!bg-crayon-rose-tint !text-crayon-rose-text !border-crayon-rose-base/50", icon: "off" },
  cannot_ask: { label: "WhatsApp call", cls: "!text-ink-3", icon: "ask" },
  off: { label: "Calling off", cls: "!text-ink-3", icon: "off" },
};
