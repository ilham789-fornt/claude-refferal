import assert from "node:assert/strict";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import { LinkStatus, Platform } from "../models.js";
import { ReferralStorage } from "../storage.js";

describe("ReferralStorage", () => {
  it("persists matches, deduplicates URLs, tracks seenPosts, and updates statuses", async () => {
    const tmpDir = await fs.mkdtemp(path.join(os.tmpdir(), "crb-store-"));
    try {
      const storePath = path.join(tmpDir, "referrals_store.json");
      const storage = new ReferralStorage(storePath);
      await storage.init();

      const match1 = {
        id: null,
        platform: Platform.X,
        postId: "101",
        postUrl: "https://x.com/alice/status/101",
        referralUrl: "https://claude.ai/referral/CodeAAA111",
        author: "@alice",
        snippet: "Free pass",
        sourceContext: "x-live",
        foundAt: new Date().toISOString(),
        linkStatus: LinkStatus.AVAILABLE,
        statusReason: "Aktif",
        lastCheckedAt: new Date().toISOString(),
      };

      const inserted1 = await storage.recordIfNew(match1, true);
      assert.equal(inserted1, true);
      assert.equal(match1.id, 1);

      const dupSameUrlDiffPost = {
        ...match1,
        id: null,
        platform: Platform.THREADS,
        postUrl: "https://www.threads.com/@bob/post/202",
      };
      assert.equal(await storage.isDuplicate(dupSameUrlDiffPost, true), true);
      assert.equal(await storage.isDuplicate(dupSameUrlDiffPost, false), false);
      assert.equal(await storage.recordIfNew(dupSameUrlDiffPost, true), false);

      // Seen posts skip repeat checks
      await storage.markPostsSeen([
        [Platform.X, "https://x.com/spam/status/999", "no_valid_referral"],
      ]);
      const unseen = await storage.filterUnseenPosts([
        { platform: Platform.X, postUrl: "https://x.com/spam/status/999" },
        { platform: Platform.X, postUrl: "https://x.com/fresh/status/1000" },
      ]);
      assert.equal(unseen.length, 1);
      assert.equal(unseen[0].postUrl, "https://x.com/fresh/status/1000");

      // Reload from disk and verify persistence
      const reloaded = new ReferralStorage(storePath);
      await reloaded.init();
      const stats = await reloaded.getStats();
      assert.equal(stats.total, 1);
      assert.equal(stats.available, 1);
      await reloaded.updateLinkStatus(1, LinkStatus.USED, "Claimed");
      const usedList = await reloaded.listMatchesByStatus(LinkStatus.USED, 10);
      assert.equal(usedList.length, 1);
      assert.equal(usedList[0].statusReason, "Claimed");
    } finally {
      await fs.rm(tmpDir, { recursive: true, force: true });
    }
  });
});
