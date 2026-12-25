import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { loadSettings } from "../config.js";
import { Platform } from "../models.js";
import {
  SessionPool,
  maskProxy,
  parseProxyConfig,
} from "../scrapers/session_pool.js";
import { ThreadsScraper } from "../scrapers/threads.js";
import { XTwitterScraper } from "../scrapers/x_twitter.js";

const MISSING_STATE = "/tmp/claude-referral-bot-missing-state.json";

function withEnv(overrides, fn) {
  const saved = new Map();
  for (const [key, value] of Object.entries(overrides)) {
    saved.set(key, process.env[key]);
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  try {
    return fn();
  } finally {
    for (const [key, value] of saved.entries()) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  }
}

describe("session pool and proxy rotation", () => {
  it("parses proxy credentials for Playwright and masks them in logs", () => {
    const cfg = parseProxyConfig("http://user-zz:p%40ss-zz@proxy.example.com:3128");
    assert.deepEqual(cfg, {
      server: "http://proxy.example.com:3128",
      username: "user-zz",
      password: "p@ss-zz",
    });
    assert.equal(
      maskProxy("http://user-zz:p%40ss-zz@proxy.example.com:3128"),
      "http://proxy.example.com:3128"
    );
    assert.equal(parseProxyConfig(""), null);
    assert.equal(maskProxy(""), "direct");
  });

  it("round-robins, pins proxies, applies cooldown, and never logs credentials", () => {
    const warnings = [];
    const logger = { warn: (msg) => warnings.push(msg), info: () => {} };
    const pool = new SessionPool(
      [
        { label: "a", auth_token: "ta" },
        { label: "b", auth_token: "tb" },
        {
          label: "c",
          auth_token: "tc",
          proxy: "socks5://explicit:pw@9.9.9.9:1080",
        },
      ],
      [
        "http://u1:secret1@1.1.1.1:8000",
        "http://u2:secret2@2.2.2.2:8000",
      ],
      60,
      logger
    );

    assert.equal(pool.length, 3);
    assert.equal(pool.slots[0].proxy, "http://u1:secret1@1.1.1.1:8000");
    assert.equal(pool.slots[1].proxy, "http://u2:secret2@2.2.2.2:8000");
    assert.equal(pool.slots[2].proxy, "socks5://explicit:pw@9.9.9.9:1080");
    assert.equal(pool.slots[0].proxyConfig.server, "http://1.1.1.1:8000");

    assert.equal(pool.acquire().label, "a");
    assert.equal(pool.acquire().label, "b");
    assert.equal(pool.acquire().label, "c");

    pool.markFailure(pool.slots[0], "HTTP 429", 30);
    assert.equal(pool.recordEmpty(pool.slots[1], "0 post", 2), false);
    assert.equal(pool.recordEmpty(pool.slots[1], "0 post", 2), true);

    const logText = warnings.join("\n");
    assert.ok(!logText.includes("secret1"));
    assert.ok(!logText.includes("secret2"));
    assert.ok(!logText.includes("explicit:pw"));
    assert.ok(logText.includes("1.1.1.1:8000"));
    assert.ok(logText.includes("2.2.2.2:8000"));

    assert.equal(pool.acquire().label, "c");
    assert.equal(pool.allCooling(), false);
    pool.markFailure(pool.slots[2], "rate limit", 30);
    assert.equal(pool.allCooling(), true);
    assert.equal(pool.acquire(), null);
  });

  it("loads session pool JSON and proxy list from env", () => {
    const xSessions = [
      {
        label: "x-a",
        auth_token: "tok-a",
        ct0: "ct0-a",
        proxy: "http://u:p@10.0.0.1:8080",
      },
    ];
    const thSessions = [
      {
        label: "th-a",
        sessionid: "sess-a",
        csrftoken: "csrf-a",
        ds_user_id: "42",
      },
    ];
    const settings = withEnv(
      {
        X_SESSION_POOL: JSON.stringify({ sessions: xSessions }),
        X_PROXY_POOL: "http://u2:p2@10.0.0.2:8080\nhttp://u3:p3@10.0.0.3:8080",
        THREADS_SESSION_POOL: JSON.stringify(thSessions),
        THREADS_PROXY_POOL: JSON.stringify(["http://u4:p4@10.0.0.4:9000"]),
        SESSION_COOLDOWN_SECONDS: "120",
      },
      () => loadSettings("/tmp/claude-referral-bot-missing.env")
    );
    assert.deepEqual(settings.xSessions, xSessions);
    assert.deepEqual(settings.xProxies, [
      "http://u2:p2@10.0.0.2:8080",
      "http://u3:p3@10.0.0.3:8080",
    ]);
    assert.deepEqual(settings.threadsSessions, thSessions);
    assert.deepEqual(settings.threadsProxies, ["http://u4:p4@10.0.0.4:9000"]);
    assert.equal(settings.sessionCooldownSeconds, 120);

    const bad = withEnv(
      {
        X_SESSION_POOL: "{not json",
        THREADS_SESSION_POOL: JSON.stringify({ wrong_key: [{ sessionid: "x" }] }),
        X_PROXY_POOL: "[broken",
        THREADS_PROXY_POOL: "",
      },
      () => loadSettings("/tmp/claude-referral-bot-missing.env")
    );
    assert.deepEqual(bad.xSessions, []);
    assert.deepEqual(bad.threadsSessions, []);
    assert.deepEqual(bad.xProxies, []);
    assert.deepEqual(bad.threadsProxies, []);
  });

  it("keeps legacy single-session X/Threads config as a one-slot pool", () => {
    const x = new XTwitterScraper({
      xEnabled: true,
      xBearerToken: null,
      xSessions: [],
      xProxies: [],
      xStorageStatePath: MISSING_STATE,
      xAuthToken: "legacy-x-token",
      xCt0: "legacy-ct0",
      xUsername: null,
      xPassword: null,
      xEmail: null,
      xNitterBaseUrl: null,
      sessionCooldownSeconds: 60,
    });
    const th = new ThreadsScraper({
      threadsEnabled: true,
      threadsAccessToken: null,
      threadsSessions: [],
      threadsProxies: [],
      threadsStorageStatePath: MISSING_STATE,
      threadsSessionid: "legacy-th-session",
      threadsCsrftoken: "legacy-csrf",
      threadsDsUserId: null,
      threadsUsername: null,
      threadsPassword: null,
      sessionCooldownSeconds: 60,
    });

    assert.equal(x._sessions.length, 1);
    assert.equal(x._sessions.slots[0].data.auth_token, "legacy-x-token");
    assert.equal(x._sessions.slots[0].proxy, null);
    assert.equal(x._poolReady(), true);
    assert.match(x.statusSummary()[1], /X_AUTH_TOKEN/);

    assert.equal(th._sessions.length, 1);
    assert.equal(th._sessions.slots[0].data.sessionid, "legacy-th-session");
    assert.equal(th._poolReady(), true);
    assert.match(th.statusSummary()[1], /THREADS_SESSIONID/);
  });

  it("rotates X to the next session after a 429 and skips when all cool down", async () => {
    const scraper = new XTwitterScraper({
      xEnabled: true,
      xBearerToken: null,
      xSessions: [
        { label: "x-1", auth_token: "t1" },
        { label: "x-2", auth_token: "t2" },
      ],
      xProxies: [],
      xStorageStatePath: MISSING_STATE,
      xAuthToken: null,
      xCt0: null,
      xUsername: null,
      xPassword: null,
      xEmail: null,
      xNitterBaseUrl: null,
      fastMode: true,
      searchQueries: ["claude.ai/referral"],
      xScanHome: false,
      xWatchProfiles: [],
      playwrightHeadless: false,
      webSearchFallback: false,
      requestTimeoutSeconds: 5,
      resolveShortUrls: false,
      sessionCooldownSeconds: 60,
    });
    const calls = [];
    scraper._ensurePlaywrightContext = async () => ({});
    scraper._scrapeXLiveTab = async (context, searchUrl, label, query, slot) => {
      calls.push(slot.label);
      if (slot.index === 0) throw new Error("429 rate limit");
      return [
        {
          platform: Platform.X,
          postId: "tweet-1",
          postUrl: "https://x.com/a/status/tweet-1",
          author: "@a",
          text: "https://claude.ai/referral/POOLX1",
          candidateUrls: [],
          sourceContext: label,
        },
      ];
    };

    let posts = await scraper._fetchViaPlaywright();
    assert.deepEqual(posts.map((p) => p.postId), ["tweet-1"]);
    assert.deepEqual(calls, ["x-1", "x-2"]);
    assert.ok(scraper._sessions.slots[0].cooldownUntilMs > Date.now());
    assert.equal(scraper._sessions.slots[1].failures, 0);

    calls.length = 0;
    posts = await scraper._fetchViaPlaywright();
    assert.deepEqual(posts.map((p) => p.postId), ["tweet-1"]);
    assert.deepEqual(calls, ["x-2"]);

    scraper._sessions.markFailure(scraper._sessions.slots[1], "429", 60);
    scraper._ensurePlaywrightContext = async () => {
      throw new Error("browser should not launch while all cooling");
    };
    posts = await scraper._fetchViaPlaywright();
    assert.deepEqual(posts, []);
    await scraper.close();
  });

  it("rotates Threads to the next session and updates cooldown state", async () => {
    const scraper = new ThreadsScraper({
      threadsEnabled: true,
      threadsAccessToken: null,
      threadsSessions: [
        { label: "th-1", sessionid: "s1" },
        { label: "th-2", sessionid: "s2" },
      ],
      threadsProxies: [],
      threadsStorageStatePath: MISSING_STATE,
      threadsSessionid: null,
      threadsCsrftoken: null,
      threadsDsUserId: null,
      threadsUsername: null,
      threadsPassword: null,
      fastMode: true,
      searchQueries: ["claude.ai/referral"],
      threadsScanHome: false,
      threadsWatchProfiles: [],
      playwrightHeadless: false,
      webSearchFallback: false,
      requestTimeoutSeconds: 5,
      resolveShortUrls: false,
      sessionCooldownSeconds: 60,
    });
    const calls = [];
    scraper._ensurePlaywrightContext = async (slot) => ({
      newPage: async () => ({
        slot,
        isClosed: () => false,
        close: async () => {},
      }),
    });
    scraper._scrapeThreadsPage = async (page, targetUrl, label) => {
      calls.push(page.slot.label);
      if (page.slot.index === 0) throw new Error("Threads 429 rate limit");
      return [
        {
          platform: Platform.THREADS,
          postId: "post-1",
          postUrl: "https://www.threads.com/@a/post/post-1",
          author: "@a",
          text: "https://claude.ai/referral/POOLTH1",
          candidateUrls: [],
          sourceContext: label,
        },
      ];
    };

    let posts = await scraper._fetchViaPlaywright();
    assert.deepEqual(posts.map((p) => p.postId), ["post-1"]);
    assert.deepEqual(calls, ["th-1", "th-2"]);
    assert.ok(scraper._sessions.slots[0].cooldownUntilMs > Date.now());
    assert.equal(scraper._sessions.slots[1].failures, 0);

    scraper._sessions.markFailure(scraper._sessions.slots[1], "429", 60);
    posts = await scraper._fetchViaPlaywright();
    assert.deepEqual(posts, []);
    await scraper.close();
  });
});
