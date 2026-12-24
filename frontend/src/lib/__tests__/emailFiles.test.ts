import { describe, expect, it } from "vitest";
import { withFile, withoutFile } from "../emailFiles";

describe("files on an email being written", () => {
  it("a file joins the email, once", () => {
    const d = withFile(null, { url: "/private/files/quote.pdf", name: "quote.pdf" }, "buyer@x.com");
    expect(d.to).toBe("buyer@x.com");
    expect(d.attachments).toEqual([{ url: "/private/files/quote.pdf", name: "quote.pdf" }]);
    const again = withFile(d, { url: "/private/files/quote.pdf", name: "quote.pdf" }, "");
    expect(again.attachments).toHaveLength(1);
    const two = withFile(again, { url: "/private/files/photo.jpg", name: "" }, "");
    expect(two.attachments?.map((a) => a.name)).toEqual(["quote.pdf", "photo.jpg"]);
  });

  it("the rest of the email is kept, and a file can be taken off", () => {
    const d = withFile({ to: "a@x.com", subject: "Quote", cc: "", inReplyToGmailId: "", html: "<p>Hi</p>" }, { url: "/f/a.pdf", name: "a.pdf" }, "");
    expect([d.subject, d.html]).toEqual(["Quote", "<p>Hi</p>"]);
    expect(withoutFile(d, "/f/a.pdf").attachments).toEqual([]);
  });
});
