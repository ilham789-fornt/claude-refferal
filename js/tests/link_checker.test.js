import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { analyzePageText, extractVisibleText } from "../link_checker.js";
import { LinkStatus } from "../models.js";

describe("link_checker", () => {
  it("extracts meta descriptions and visible body without scripts or styles", () => {
    const html = `
      <html><head>
        <meta property="og:description" content="You've been invited to try Claude!" />
        <style>.x{color:red}</style>
        <script>console.log("secret expired should not match");</script>
      </head><body><h1>Claim your free pass</h1></body></html>
    `;
    const vis = extractVisibleText(html);
    assert.match(vis, /invited to try Claude/i);
    assert.match(vis, /Claim your free pass/i);
    assert.doesNotMatch(vis, /secret expired/);
  });

  it("detects AVAILABLE, USED, and anti-bot UNKNOWN states", () => {
    const avail = analyzePageText(
      200,
      "https://claude.ai/referral/Hk7QkPu6rQ",
      "You've been invited to try Claude. Accept invite to claim your guest pass."
    );
    assert.equal(avail.status, LinkStatus.AVAILABLE);

    const used = analyzePageText(
      200,
      "https://claude.ai/referral/Hk7QkPu6rQ",
      "Sorry, this referral has already been redeemed and is no longer valid."
    );
    assert.equal(used.status, LinkStatus.USED);

    const notFound = analyzePageText(404, "https://claude.ai/referral/Bad", "Not Found");
    assert.equal(notFound.status, LinkStatus.USED);

    const cf = analyzePageText(
      403,
      "https://claude.ai/referral/Hk7QkPu6rQ",
      "Just a moment...",
      "<html>Just a moment... cf-turnstile</html>",
      { server: "cloudflare", "cf-mitigated": "challenge" }
    );
    assert.equal(cf.status, LinkStatus.UNKNOWN);

    const rateLimited = analyzePageText(429, "https://claude.ai/referral/X", "Too many");
    assert.equal(rateLimited.status, LinkStatus.UNKNOWN);
  });
});
