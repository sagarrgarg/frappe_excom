import { describe, expect, it } from "vitest";
import { CALL_LOOK, type CallState } from "./callLook";

describe("the one WhatsApp call button", () => {
  it("is green to call, amber while waiting, red when declined, grey when it cannot work", () => {
    expect(CALL_LOOK.allowed.cls).toContain("green");
    expect(CALL_LOOK.waiting.cls).toContain("amber");
    expect(CALL_LOOK.limit.cls).toContain("amber");
    expect(CALL_LOOK.rejected.cls).toContain("rose");
    expect(CALL_LOOK.off.cls).toContain("ink-3");
  });
  it("has a look for every state the server sends", () => {
    const states: CallState[] = ["off", "allowed", "limit", "rejected", "waiting", "ask", "cannot_ask"];
    for (const s of states) expect(CALL_LOOK[s].label).toBeTruthy();
  });
});
