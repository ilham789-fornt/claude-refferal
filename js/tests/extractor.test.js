import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  compileExtraPatterns,
  extractMatchesFromPost,
  isPostFresh,
  normalizeReferralUrl,
  parseSocialTimestamp,
  unwrapRedirectUrl,
} from "../extractor.js";
import { Platform } from "../models.js";

describe("extractor", () => {
  it("unwraps l.threads.com redirect and normalizes tracking params", () => {
    const wrapped =
      "https://l.threads.com/?u=https%3A%2F%2Fclaude.ai%2Freferral%2FHk7QkPu6rQ%3Futm_source%3Dthreads&e=AT123";
    assert.equal(
      unwrapRedirectUrl(wrapped),
      "https://claude.ai/referral/Hk7QkPu6rQ?utm_source=threads"
    );
    assert.equal(
      normalizeReferralUrl(wrapped),
      "https://claude.ai/referral/Hk7QkPu6rQ"
    );
  });

  it("extracts valid referral links and skips truncated or bare /referral paths in strictUrlOnly mode", () => {
    const post = {
      platform: Platform.THREADS,
      postId: "Dh123",
      postUrl: "https://www.threads.com/@user/post/Dh123",
      author: "@user",
      text: "Nih link referral claude.ai/referral/l2ZIa… dan juga info umum https://claude.ai/referral/ nih link asli https://claude.ai/referral/Hk7QkPu6rQ?utm_campaign=share",
      candidateUrls: [
        "https://l.threads.com/?u=http%3A%2F%2Fclaude.ai%2Freferral%2F&e=abc",
        "https://l.threads.com/?u=https%3A%2F%2Fclaude.ai%2Freferral%2FHk7QkPu6rQ%3Ffbclid%3D99&e=xyz",
      ],
      sourceContext: "threads-live",
      createdAt: new Date().toISOString(),
    };

    const matches = extractMatchesFromPost(post, true);
    assert.equal(matches.length, 1);
    assert.equal(matches[0].referralUrl, "https://claude.ai/referral/Hk7QkPu6rQ");
    assert.equal(matches[0].platform, Platform.THREADS);
  });

  it("supports custom EXTRA_REFERRAL_REGEX patterns", () => {
    const extra = compileExtraPatterns(["https?://custom\\.promo/[A-Za-z0-9]{6,}"]);
    const post = {
      platform: Platform.X,
      postId: "99",
      postUrl: "https://x.com/a/status/99",
      author: "@a",
      text: "Try this promo https://custom.promo/ABC123X for Claude",
      candidateUrls: [],
      sourceContext: "x-live",
      createdAt: new Date().toISOString(),
    };
    const matches = extractMatchesFromPost(post, true, extra);
    assert.equal(matches.length, 1);
    assert.equal(matches[0].referralUrl, "https://custom.promo/ABC123X");
  });

  it("parses relative timestamps and filters stale posts with isPostFresh", () => {
    const now = new Date("2026-12-25T10:00:00Z");
    const ts5m = parseSocialTimestamp("", "moss @moss · 5m\nfree claude", now);
    assert.ok(ts5m);
    assert.equal(now.getTime() - ts5m.getTime(), 5 * 60_000);

    const freshPost = {
      platform: Platform.X,
      postId: "1",
      postUrl: "https://x.com/u/status/1",
      author: "@u",
      text: "free claude https://claude.ai/referral/ValidCode1",
      createdAt: new Date("2026-12-25T09:52:00Z").toISOString(),
    };
    const stalePost = {
      platform: Platform.X,
      postId: "2",
      postUrl: "https://x.com/u/status/2",
      author: "@u",
      text: "free claude https://claude.ai/referral/ValidCode2",
      createdAt: new Date("2026-12-25T09:30:00Z").toISOString(),
    };

    assert.equal(isPostFresh(freshPost, 0, 15, now), true);
    assert.equal(isPostFresh(stalePost, 0, 15, now), false);
  });
});
