import assert from "node:assert/strict";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import {
  BOT_MENU_COMMANDS,
  buildMatchReplyMarkup,
  buildMenuReplyMarkup,
  buildQuickReplyKeyboard,
  formatLinksListPages,
  formatMatchHtml,
} from "../formatter.js";
import { LinkStatus, Platform } from "../models.js";
import { ReferralMonitor } from "../monitor.js";
import { ReferralStorage } from "../storage.js";

describe("ReferralMonitor & formatter", () => {
  it("notifies valid fresh posts immediately, ignores stale/invalid posts permanently, and emits status changes", async () => {
    const tmpDir = await fs.mkdtemp(path.join(os.tmpdir(), "crb-mon-"));
    try {
      const storage = new ReferralStorage(path.join(tmpDir, "store.json"));
      await storage.init();

      let xFetchCount = 0;
      const fastXScraper = {
        platform: Platform.X,
        statusSummary: () => [true, "Mock X"],
        async fetchRecentPosts() {
          xFetchCount += 1;
          return [
            {
              platform: Platform.X,
              postId: "invalid-1",
              postUrl: "https://x.com/u/status/invalid-1",
              author: "@u",
              text: "No real link https://claude.ai/referral/",
              candidateUrls: [],
              sourceContext: "x-live",
              createdAt: new Date().toISOString(),
            },
            {
              platform: Platform.X,
              postId: "valid-1",
              postUrl: "https://x.com/u/status/valid-1",
              author: "@alice",
              text: "Take this https://claude.ai/referral/Fresh999",
              candidateUrls: [],
              sourceContext: "x-live",
              createdAt: new Date().toISOString(),
            },
          ];
        },
        async close() {},
      };

      const slowRedditScraper = {
        platform: Platform.REDDIT,
        statusSummary: () => [true, "Mock Reddit"],
        async fetchRecentPosts() {
          await new Promise((r) => setTimeout(r, 40));
          return [];
        },
        async close() {},
      };

      let checkStatusToReturn = LinkStatus.AVAILABLE;
      const fakeChecker = {
        async checkUrl(url) {
          return {
            url,
            status: checkStatusToReturn,
            reason:
              checkStatusToReturn === LinkStatus.AVAILABLE ? "Aktif" : "Sudah dipakai",
            checkedAt: new Date().toISOString(),
          };
        },
        async close() {},
      };

      const notified = [];
      const statusChanges = [];
      const monitor = new ReferralMonitor({
        settings: {
          pollIntervalSeconds: 6,
          maxInitialNotifications: 5,
          maxPostAgeHours: 1,
          maxPostAgeMinutes: 15,
          linkCheckTimeoutSeconds: 4,
          dedupByReferralUrl: true,
          referralStrictUrlOnly: true,
          extraReferralRegex: [],
          autoCheckLinks: true,
          notifyUsedLinks: true,
          recheckIntervalSeconds: 300,
          recheckBatchSize: 5,
          notifyStatusChanges: true,
        },
        storage,
        scrapers: [slowRedditScraper, fastXScraper],
        linkChecker: fakeChecker,
        onMatch: async (m) => {
          notified.push(m);
        },
        onStatusChange: async (m, oldS, newS) => {
          statusChanges.push([m.id, oldS, newS]);
        },
      });

      const [matches1, results1] = await monitor.scanOnce();
      assert.equal(xFetchCount, 1);
      assert.equal(matches1.length, 1);
      assert.equal(notified.length, 1);
      assert.equal(notified[0].referralUrl, "https://claude.ai/referral/Fresh999");
      assert.equal(results1.length, 2);

      // Second scan returns the exact same invalid + valid posts -> unseen filter skips them completely
      const [matches2] = await monitor.scanOnce();
      assert.equal(matches2.length, 0);
      assert.equal(notified.length, 1);

      // Now simulate link becoming USED on recheck
      checkStatusToReturn = LinkStatus.USED;
      const changes = await monitor.recheckLinks(10, 0, true);
      assert.equal(changes.length, 1);
      assert.deepEqual(statusChanges, [[1, LinkStatus.AVAILABLE, LinkStatus.USED]]);

      await monitor.stop();
    } finally {
      await fs.rm(tmpDir, { recursive: true, force: true });
    }
  });

  it("formats Telegram HTML, 1-click copy_text button, and Garis 3 menu", () => {
    const match = {
      id: 7,
      platform: Platform.X,
      postId: "7",
      postUrl: "https://x.com/alice/status/7",
      referralUrl: "https://claude.ai/referral/Hk7QkPu6rQ",
      author: "@alice",
      snippet: "Free Claude invite pass <special>",
      sourceContext: "x-live",
      linkStatus: LinkStatus.AVAILABLE,
      statusReason: "Tersedia",
    };

    const html = formatMatchHtml(match);
    assert.match(html, /<code>https:\/\/claude\.ai\/referral\/Hk7QkPu6rQ<\/code>/);
    assert.match(html, /&lt;special&gt;/);

    const markup = buildMatchReplyMarkup(match);
    assert.deepEqual(markup.inline_keyboard[0][0], {
      text: "📋 Copy Link Referral (1-Klik)",
      copy_text: { text: "https://claude.ai/referral/Hk7QkPu6rQ" },
    });

    assert.ok(BOT_MENU_COMMANDS.some((c) => c.command === "menu"));
    assert.ok(BOT_MENU_COMMANDS.some((c) => c.command === "list"));
    assert.match(
      buildMenuReplyMarkup(false).inline_keyboard[3][0].text,
      /Jeda Bot/
    );
    assert.match(
      buildMenuReplyMarkup(true).inline_keyboard[3][0].text,
      /Lanjutkan Bot/
    );
    assert.equal(buildQuickReplyKeyboard().is_persistent, true);

    const pages = formatLinksListPages(
      [match],
      { available: 1, used: 0, unknown: 0, total: 1 },
      null
    );
    assert.equal(pages.length, 1);
    assert.match(pages[0], /#7/);
  });
});
