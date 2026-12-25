import assert from "node:assert/strict";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import { extractMatchesFromPost, unmaskObfuscatedText } from "../extractor.js";
import { GeminiAgent, GeminiWebDiscoveryScraper } from "../gemini_agent.js";
import { Platform } from "../models.js";
import { ReferralMonitor } from "../monitor.js";
import { BlueskyScraper } from "../scrapers/bluesky.js";
import { GitHubScraper } from "../scrapers/github.js";
import { HackerNewsScraper } from "../scrapers/hackernews.js";
import { MastodonScraper } from "../scrapers/mastodon.js";
import { ReferralStorage } from "../storage.js";

describe("Multi-Agents & Gemini Flash-Lite Agent", () => {
  it("unmasks obfuscated URLs like claude[.]ai at zero API cost", () => {
    const raw =
      "Ambil gratis claude[.]ai/referral/Hk7QkPu6rQ dan hxxps://claude (dot) ai / invite / Pass999";
    assert.match(unmaskObfuscatedText(raw), /claude\.ai\/referral\/Hk7QkPu6rQ/);
    assert.match(unmaskObfuscatedText(raw), /https:\/\/claude\.ai\/invite\/Pass999/);

    const post = {
      platform: Platform.BLUESKY,
      postId: "1",
      postUrl: "https://bsky.app/profile/did:plc:abc/post/1",
      author: "@user",
      text: raw,
      candidateUrls: [],
      createdAt: new Date().toISOString(),
    };
    const matches = extractMatchesFromPost(post, true);
    assert.deepEqual(
      matches.map((m) => m.referralUrl).sort(),
      [
        "https://claude.ai/invite/Pass999",
        "https://claude.ai/referral/Hk7QkPu6rQ",
      ]
    );
  });

  it("parses Bluesky Jetstream, Hacker News, Mastodon, and GitHub payloads", () => {
    const bsky = BlueskyScraper.parseJetstreamEvent({
      kind: "commit",
      did: "did:plc:xyz",
      commit: {
        operation: "create",
        collection: "app.bsky.feed.post",
        rkey: "3k9",
        record: {
          text: "Free Claude guest pass!",
          createdAt: "2026-12-25T12:00:00Z",
          embed: { external: { uri: "https://claude.ai/referral/BskyCode7" } },
        },
      },
    });
    assert.equal(bsky.platform, Platform.BLUESKY);
    assert.ok(bsky.candidateUrls.includes("https://claude.ai/referral/BskyCode7"));

    assert.equal(
      BlueskyScraper.parseJetstreamEvent({
        kind: "commit",
        did: "did:plc:1",
        commit: {
          operation: "create",
          collection: "app.bsky.feed.post",
          rkey: "2",
          record: { text: "Claude Monet exhibit" },
        },
      }),
      null
    );

    const hn = HackerNewsScraper.parseHits({
      hits: [
        {
          objectID: "445566",
          author: "pg",
          comment_text:
            '<p>Pass <a href="https://claude.ai/referral/HNPass88">link</a></p>',
          created_at_i: 1798192800,
          _tags: ["comment"],
        },
      ],
    });
    assert.equal(hn.length, 1);
    assert.equal(hn[0].platform, Platform.HACKERNEWS);
    assert.ok(hn[0].candidateUrls.includes("https://claude.ai/referral/HNPass88"));

    const masto = MastodonScraper.parseStatuses(
      [
        {
          id: "8899",
          url: "https://mastodon.social/@dev/8899",
          created_at: "2026-12-25T12:00:00Z",
          account: { acct: "dev" },
          content: '<p><a href="https://claude.ai/referral/MastoPass1">invite</a></p>',
        },
      ],
      "mastodon.social"
    );
    assert.equal(masto.length, 1);
    assert.equal(masto[0].platform, Platform.MASTODON);
    assert.ok(masto[0].candidateUrls.includes("https://claude.ai/referral/MastoPass1"));

    const gh = GitHubScraper.parseIssues({
      items: [
        {
          id: 77,
          html_url: "https://github.com/org/repo/issues/1",
          title: "Claude guest pass",
          body: "https://claude.ai/referral/GitHubPass2",
          user: { login: "octo" },
          created_at: "2026-12-25T12:00:00Z",
        },
      ],
    });
    assert.equal(gh.length, 1);
    assert.equal(gh[0].platform, Platform.GITHUB);
  });

  it("uses Gemini Flash-Lite extractor only on promising posts, throttles web discovery, and integrates with monitor", async () => {
    const calls = [];
    const responses = [
      {
        candidates: [
          {
            content: {
              parts: [
                {
                  text: JSON.stringify({
                    referral_urls: [
                      "https://claude.ai/referral/SplitCode77",
                      "https://bad.invalid/ignore",
                    ],
                  }),
                },
              ],
            },
          },
        ],
      },
      {
        candidates: [
          {
            content: {
              parts: [
                {
                  text: JSON.stringify([
                    {
                      post_url: "https://blog.example.org/claude",
                      referral_url: "https://claude.ai/referral/WebFound99",
                      author: "blogger",
                      snippet: "Fresh guest pass",
                    },
                  ]),
                },
              ],
            },
          },
        ],
      },
    ];

    const fakeFetch = async (url, init) => {
      calls.push([String(url), JSON.parse(init.body)]);
      const payload = responses.shift() || { candidates: [] };
      return new Response(JSON.stringify(payload), { status: 200 });
    };

    const settings = {
      geminiApiKey: "test-key",
      geminiModel: "gemini-2.5-flash-lite",
      geminiAiExtractor: true,
      geminiMaxDailyCalls: 2,
      geminiWebDiscovery: true,
      geminiWebSearchIntervalSeconds: 300,
      geminiMaxDailySearches: 1,
      requestTimeoutSeconds: 15,
      searchQueries: ["claude.ai/referral"],
      pollIntervalSeconds: 6,
      maxInitialNotifications: 5,
      maxPostAgeHours: 1,
      maxPostAgeMinutes: 30,
      linkCheckTimeoutSeconds: 4,
      dedupByReferralUrl: true,
      referralStrictUrlOnly: true,
      extraReferralRegex: [],
      autoCheckLinks: false,
      notifyUsedLinks: true,
      recheckIntervalSeconds: 300,
      recheckBatchSize: 5,
      notifyStatusChanges: false,
    };

    const agent = new GeminiAgent(settings, fakeFetch);
    assert.deepEqual(
      await agent.extractMatchesFromPost(
        {
          platform: Platform.X,
          postId: "0",
          postUrl: "https://x.com/a/status/0",
          author: "@a",
          text: "Morning coffee outside",
          candidateUrls: [],
        },
        true
      ),
      []
    );
    assert.equal(calls.length, 0);

    const extracted = await agent.extractMatchesFromPost(
      {
        platform: Platform.X,
        postId: "1",
        postUrl: "https://x.com/a/status/1",
        author: "@a",
        text: "Claude referral pass gratis: gabung claude dengan kode SplitCode77",
        candidateUrls: [],
        createdAt: new Date().toISOString(),
      },
      true
    );
    assert.equal(extracted.length, 1);
    assert.equal(extracted[0].referralUrl, "https://claude.ai/referral/SplitCode77");
    assert.match(calls[0][0], /gemini-2\.5-flash-lite/);

    const webScraper = new GeminiWebDiscoveryScraper(agent);
    const webPosts = await webScraper.fetchRecentPosts();
    assert.equal(webPosts.length, 1);
    assert.equal(webPosts[0].platform, Platform.WEB);
    assert.deepEqual(await webScraper.fetchRecentPosts(), []);

    const tmpDir = await fs.mkdtemp(path.join(os.tmpdir(), "crb-ai-"));
    try {
      const storage = new ReferralStorage(path.join(tmpDir, "store.json"));
      await storage.init();
      const notified = [];
      const monitor = new ReferralMonitor({
        settings,
        storage,
        scrapers: [
          {
            platform: Platform.WEB,
            statusSummary: () => [true, "Mock Web"],
            async fetchRecentPosts() {
              return webPosts;
            },
            async close() {},
          },
        ],
        geminiAgent: agent,
        onMatch: async (m) => {
          notified.push(m);
        },
      });
      const [matches] = await monitor.scanOnce();
      assert.equal(matches.length, 1);
      assert.equal(notified.length, 1);
      assert.equal(notified[0].referralUrl, "https://claude.ai/referral/WebFound99");
      const stats = await storage.getStats();
      assert.equal(stats.web, 1);
      await monitor.stop();
    } finally {
      await fs.rm(tmpDir, { recursive: true, force: true });
    }
  });
});
