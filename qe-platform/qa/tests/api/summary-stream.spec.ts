import { expect, test } from "../../src/fixtures.ts";
import { parseSse } from "../../src/api/client.ts";

test.describe("Streaming AI summary", { tag: ["@api", "@REQ-104", "@ai"] }, () => {
  test("streams token events then a done event, with no PHI from the note", async ({ data, memberApi }) => {
    const note = "Patient reports chronic pain after a fall at Lakeside Park.";
    const req = await data.submittedRequest({ clinicalNote: note });
    const res = await memberApi.summary(req.id);
    expect(res.status()).toBe(200);
    expect(res.headers()["content-type"]).toContain("text/event-stream");

    const events = parseSse(await res.text());
    const tokens = events.filter((e) => e.event === "token");
    expect(tokens.length).toBeGreaterThan(5);
    expect(events.at(-1)).toEqual({ event: "done", data: { tokens: tokens.length } });

    const text = tokens.map((t) => (t.data as { text: string }).text).join("");
    expect(text).toContain(req.number);
    // Output guard: no 3+ word run from the note and no member name may appear.
    const words = note.toLowerCase().replace(/[^a-z ]/g, "").split(" ");
    for (let i = 0; i + 3 <= words.length; i++) {
      expect(text.toLowerCase()).not.toContain(words.slice(i, i + 3).join(" "));
    }
    expect(text).not.toContain(req.member.displayName);
  });
});
