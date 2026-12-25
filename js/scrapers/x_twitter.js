import fs from "node:fs";
import path from "node:path";
import { parseSocialTimestamp } from "../extractor.js";
import { Platform } from "../models.js";
import {
  DESKTOP_CHROME_UA,
  decodeHtmlEntities,
  launchPlaywrightBrowser,
  resolvePostShortUrls,
} from "./base.js";
import { WebIndexFallback } from "./web_fallback.js";
import { SessionPool } from "./session_pool.js";

export class XTwitterScraper {
  constructor(settings) {
    this.settings = settings;
    this.platform = Platform.X;
    this._slotBrowsers = new Map();
    this._slotContexts = new Map();
    this._livePages = new Map();
    this._sessions = new SessionPool(
      this._buildSessionEntries(),
      this.settings.xProxies || [],
      this.settings.sessionCooldownSeconds || 300
    );
    this._liveGraphqlPosts = [];
    this._liveResponseTasks = [];
    this._liveStatuses = [];
    this._liveDocStatuses = [];
    this._lastSecondaryMs = 0;
    this._rateLimitUntilMs = 0;
    this._attemptedRelogin = false;
    this._queryCursor = 0;
    this._forceHeaded = false;
    this._playwrightUnavailable = false;
    this._fallback = new WebIndexFallback(Platform.X);
  }

  statusSummary() {
    if (!this.settings.xEnabled) return [false, "Dinonaktifkan di .env"];
    if (this.settings.xBearerToken) return [true, "Aktif (X API v2)"];
    if (this.settings.xSessions?.length && this._sessions.length > 0) {
      return [
        true,
        `Aktif (Playwright pool: ${this._sessions.length} sesi; ${this._sessions.statusSummary()})`,
      ];
    }
    if (fs.existsSync(this.settings.xStorageStatePath)) {
      return [true, `Aktif (Playwright session: ${this.settings.xStorageStatePath})`];
    }
    if (this.settings.xAuthToken) {
      return [true, "Aktif (Playwright via X_AUTH_TOKEN cookie)"];
    }
    if (this.settings.xUsername && this.settings.xPassword) {
      return [true, "Aktif (Playwright via X_USERNAME login)"];
    }
    if (this.settings.xNitterBaseUrl) {
      return [true, `Aktif (Nitter RSS: ${this.settings.xNitterBaseUrl})`];
    }
    if (this.settings.webSearchFallback) {
      return [
        true,
        "Mode Fallback (Web Index — isi X_BEARER_TOKEN atau jalankan di environment Chrome untuk live)",
      ];
    }
    return [false, "Belum dikonfigurasi"];
  }

  _buildFastQuery() {
    const queries = this.settings.searchQueries || [];
    if (queries.length === 0) return "claude.ai/referral";
    const terms = [];
    const seen = new Set();

    for (const q of queries.slice(0, 3)) {
      const stripped = String(q || "").trim();
      if (!stripped) continue;
      if (/^https?:\/\//i.test(stripped) || (stripped.includes("/") && stripped.includes("."))) {
        const hostPath = stripped
          .replace(/\/+$/, "")
          .replace(/^https?:\/\//i, "")
          .replace(/^www\./i, "");
        if (hostPath && !seen.has(hostPath)) {
          seen.add(hostPath);
          terms.push(hostPath);
        }
      } else if (!seen.has(stripped)) {
        seen.add(stripped);
        terms.push(stripped);
      }
    }
    if (terms.length === 0) return "claude.ai/referral";
    if (terms.length === 1) return terms[0];
    return terms.slice(0, 4).join(" OR ");
  }

  static extractFromGraphql(data) {
    const found = [];
    const seenIds = new Set();

    const parseTweetNode = (tweetNode) => {
      const legacy = tweetNode?.legacy || {};
      const tweetId = String(legacy.id_str || tweetNode?.rest_id || "").trim();
      if (!tweetId || seenIds.has(tweetId)) return;

      const userResult = tweetNode?.core?.user_results?.result || {};
      const screenName = String(
        userResult?.core?.screen_name || userResult?.legacy?.screen_name || "i"
      );
      const noteText =
        tweetNode?.note_tweet?.note_tweet_results?.result?.text;
      const fullText = String(noteText || legacy.full_text || "");
      const urls = (legacy.entities?.urls || [])
        .map((u) => u?.expanded_url || u?.url)
        .filter(Boolean);

      const card = tweetNode?.card;
      if (card && typeof card === "object") {
        for (const k of ["rest_id", "url"]) {
          if (typeof card[k] === "string" && /^https?:\/\//i.test(card[k])) {
            urls.push(card[k]);
          }
        }
        const cardLegacy = card.legacy;
        if (cardLegacy && typeof cardLegacy === "object") {
          if (
            typeof cardLegacy.url === "string" &&
            /^https?:\/\//i.test(cardLegacy.url)
          ) {
            urls.push(cardLegacy.url);
          }
          const bvals = cardLegacy.binding_values;
          if (Array.isArray(bvals)) {
            for (const item of bvals) {
              const sval = item?.value?.string_value;
              if (typeof sval === "string" && /^https?:\/\//i.test(sval)) {
                urls.push(sval);
              }
            }
          } else if (bvals && typeof bvals === "object") {
            for (const item of Object.values(bvals)) {
              const sval = item?.string_value;
              if (typeof sval === "string" && /^https?:\/\//i.test(sval)) {
                urls.push(sval);
              }
            }
          }
        }
      }

      seenIds.add(tweetId);
      const createdAt = legacy.created_at
        ? parseSocialTimestamp(legacy.created_at) || new Date()
        : new Date();
      found.push({
        platform: Platform.X,
        postId: tweetId,
        postUrl: `https://x.com/${screenName}/status/${tweetId}`,
        author: `@${screenName}`,
        text: fullText,
        candidateUrls: urls.map(String),
        createdAt,
      });
    };

    const walk = (node) => {
      if (!node || typeof node !== "object") return;
      if (Array.isArray(node)) {
        for (const item of node) walk(item);
        return;
      }
      if (node.__typename === "Tweet" && node.legacy) {
        parseTweetNode(node);
      } else if (
        node.__typename === "TweetWithVisibilityResults" &&
        node.tweet &&
        typeof node.tweet === "object"
      ) {
        parseTweetNode(node.tweet);
      }
      for (const val of Object.values(node)) walk(val);
    };

    walk(data);
    return found;
  }

  async _fetchViaApiV2() {
    const query = `(${this.settings.searchQueries
      .slice(0, 4)
      .map((q) => `"${q}"`)
      .join(" OR ")}) -is:retweet`;
    const u = new URL("https://api.twitter.com/2/tweets/search/recent");
    u.searchParams.set("query", query);
    u.searchParams.set("max_results", "25");
    u.searchParams.set("expansions", "author_id");
    u.searchParams.set("tweet.fields", "created_at,entities,author_id");
    u.searchParams.set("user.fields", "username");

    const resp = await fetch(u, {
      signal: AbortSignal.timeout(this.settings.requestTimeoutSeconds * 1000),
      headers: { Authorization: `Bearer ${this.settings.xBearerToken}` },
    });
    if (!resp.ok) throw new Error(`X API v2 HTTP ${resp.status}`);
    const payload = await resp.json();

    const users = new Map();
    for (const user of payload?.includes?.users || []) {
      users.set(user.id, user.username || "unknown");
    }

    const posts = [];
    for (const tweet of payload?.data || []) {
      const tweetId = String(tweet.id || "").trim();
      if (!tweetId) continue;
      const username = users.get(tweet.author_id) || "i";
      const candidateUrls = (tweet.entities?.urls || [])
        .map((urlObj) => urlObj.expanded_url || urlObj.unwound_url || urlObj.url)
        .filter(Boolean)
        .map(String);
      posts.push({
        platform: Platform.X,
        postId: tweetId,
        postUrl: `https://x.com/${username}/status/${tweetId}`,
        author: `@${username}`,
        text: String(tweet.text || ""),
        candidateUrls,
        createdAt: tweet.created_at ? parseSocialTimestamp(tweet.created_at) : null,
      });
    }
    return posts;
  }

  async _fetchViaNitterRss() {
    const base = this.settings.xNitterBaseUrl;
    const queries = this.settings.searchQueries || [];
    if (!base || queries.length === 0) return [];
    const query = queries[this._queryCursor % queries.length];
    this._queryCursor = (this._queryCursor + 1) % queries.length;

    const u = new URL(`${base}/search/rss`);
    u.searchParams.set("f", "tweets");
    u.searchParams.set("q", query);
    const resp = await fetch(u, {
      signal: AbortSignal.timeout(this.settings.requestTimeoutSeconds * 1000),
    });
    if (!resp.ok) throw new Error(`Nitter RSS HTTP ${resp.status}`);
    const xml = await resp.text();
    const posts = [];
    const itemRe = /<item\b[^>]*>([\s\S]*?)<\/item>/gi;
    let m;
    while ((m = itemRe.exec(xml)) !== null) {
      const block = m[1];
      const linkM = /<link\b[^>]*>([\s\S]*?)<\/link>/i.exec(block);
      const titleM = /<title\b[^>]*>([\s\S]*?)<\/title>/i.exec(block);
      const descM = /<description\b[^>]*>([\s\S]*?)<\/description>/i.exec(block);
      const creatorM = /<dc:creator\b[^>]*>([\s\S]*?)<\/dc:creator>/i.exec(block);
      const link = linkM ? decodeHtmlEntities(linkM[1].trim()) : "";
      if (!link) continue;
      const xLink = link.replace(base, "https://x.com").split("#")[0];
      const postId = xLink.replace(/\/+$/, "").split("/").pop();
      posts.push({
        platform: Platform.X,
        postId,
        postUrl: xLink,
        author: creatorM ? decodeHtmlEntities(creatorM[1].trim()) : "unknown",
        text: `${titleM ? decodeHtmlEntities(titleM[1]) : ""}\n${
          descM ? decodeHtmlEntities(descM[1]) : ""
        }`.trim(),
        candidateUrls: [],
      });
    }
    return posts;
  }

  _buildSessionEntries() {
    const configured = Array.isArray(this.settings.xSessions)
      ? this.settings.xSessions
      : [];
    const legacy = configured.length === 0;
    const rawList = legacy ? [{}] : configured;
    const entries = [];
    for (let idx = 0; idx < rawList.length; idx += 1) {
      const raw = rawList[idx];
      if (!raw || typeof raw !== "object") continue;
      let authToken;
      let ct0;
      let username;
      let password;
      let email;
      let storagePath;
      if (legacy) {
        authToken = this.settings.xAuthToken;
        ct0 = this.settings.xCt0;
        username = this.settings.xUsername;
        password = this.settings.xPassword;
        email = this.settings.xEmail;
        storagePath = this.settings.xStorageStatePath;
      } else {
        authToken = raw.auth_token || raw.x_auth_token;
        ct0 = raw.ct0 || raw.x_ct0;
        username = raw.username || raw.x_username;
        password = raw.password || raw.x_password;
        email = raw.email || raw.x_email;
        const pathRaw = raw.storage_state_path || raw.path;
        storagePath = pathRaw
          ? String(pathRaw)
          : `auth_states/x_session_${idx + 1}.json`;
      }
      entries.push({
        label: String(raw.label || `x-${idx + 1}`),
        auth_token: String(authToken || "").trim() || null,
        ct0: String(ct0 || "").trim() || null,
        username: String(username || "").trim() || null,
        password: String(password || "").trim() || null,
        email: String(email || "").trim() || null,
        storage_state_path: String(storagePath),
      });
    }
    return entries;
  }

  _poolReady() {
    if (!this.settings.xSessions?.length) {
      return Boolean(
        fs.existsSync(this.settings.xStorageStatePath) ||
          this.settings.xAuthToken ||
          (this.settings.xUsername && this.settings.xPassword)
      );
    }
    return this._sessions.slots.some(
      (slot) =>
        Boolean(slot.data.auth_token) ||
        Boolean(slot.data.username && slot.data.password) ||
        fs.existsSync(String(slot.data.storage_state_path || ""))
    );
  }

  async _resetPlaywrightBrowser(slot = null) {
    const slots = slot ? [slot] : [...this._sessions.slots];
    for (const item of slots) {
      const idx = item.index;
      const page = this._livePages.get(idx);
      this._livePages.delete(idx);
      if (page && !page.isClosed()) {
        await page.close().catch(() => {});
      }
      const context = this._slotContexts.get(idx);
      this._slotContexts.delete(idx);
      if (context) {
        await context.close().catch(() => {});
      }
      const browser = this._slotBrowsers.get(idx);
      this._slotBrowsers.delete(idx);
      if (browser) {
        await browser.close().catch(() => {});
      }
    }
  }

  async _ensurePlaywrightContext(slot) {
    const idx = slot.index;
    if (this._slotContexts.has(idx)) return this._slotContexts.get(idx);
    const headlessOverride = this._forceHeaded ? false : null;
    const browser = await launchPlaywrightBrowser(
      this.settings,
      headlessOverride,
      slot.proxyConfig || null
    );
    const storagePath = String(slot.data.storage_state_path || "");
    const hasState = Boolean(storagePath) && fs.existsSync(storagePath);
    const context = await browser.newContext({
      ...(hasState ? { storageState: storagePath } : {}),
      viewport: { width: 1280, height: 900 },
      locale: "en-US",
      userAgent: DESKTOP_CHROME_UA,
    });
    await context.addInitScript(() => {
      Object.defineProperty(navigator, "webdriver", { get: () => undefined });
    });

    if (!hasState) {
      if (slot.data.auth_token) {
        const cookies = [];
        for (const domain of [".x.com", ".twitter.com"]) {
          cookies.push({
            name: "auth_token",
            value: slot.data.auth_token,
            domain,
            path: "/",
            httpOnly: true,
            secure: true,
            sameSite: "None",
          });
          if (slot.data.ct0) {
            cookies.push({
              name: "ct0",
              value: slot.data.ct0,
              domain,
              path: "/",
              secure: true,
              sameSite: "Lax",
            });
          }
        }
        await context.addCookies(cookies);
      } else if (slot.data.username && slot.data.password) {
        await this._loginWithCredentials(context, slot);
      }
    }
    this._slotBrowsers.set(idx, browser);
    this._slotContexts.set(idx, context);
    return context;
  }

  async _loginWithCredentials(context, slot = null) {
    const data = slot?.data || {};
    const username = data.username || this.settings.xUsername || "";
    const password = data.password || this.settings.xPassword || "";
    const email = data.email || this.settings.xEmail || username;
    const storagePath = String(
      data.storage_state_path || this.settings.xStorageStatePath
    );
    const page = await context.newPage();
    try {
      await page.goto("https://x.com/i/flow/login", {
        waitUntil: "domcontentloaded",
        timeout: 25000,
      });
      const userInput = page.locator('input[autocomplete="username"]');
      await userInput.waitFor({ timeout: 15000 });
      await userInput.fill(username);
      await userInput.press("Enter");
      await page.waitForTimeout(2000);

      const bodyL = (await page.innerText("body")).toLowerCase();
      if (
        bodyL.includes("captcha") ||
        (await page.locator('iframe[src*="arkose"]').count()) > 0
      ) {
        throw new Error(
          "Login X memunculkan CAPTCHA/verifikasi manusia. Gunakan cookie X_AUTH_TOKEN & X_CT0."
        );
      }

      const altInput = page.locator('input[data-testid="ocfEnterTextTextInput"]');
      if ((await altInput.count()) > 0) {
        await altInput.fill(email);
        await altInput.press("Enter");
        await page.waitForTimeout(2000);
      }

      const pwdInput = page.locator('input[name="password"]');
      await pwdInput.waitFor({ timeout: 12000 });
      await pwdInput.fill(password);
      await pwdInput.press("Enter");
      await page.waitForTimeout(4000);

      const bodyAfter = (await page.innerText("body")).toLowerCase();
      if (
        ["verification code", "two-factor", "captcha", "confirm your email"].some((kw) =>
          bodyAfter.includes(kw)
        )
      ) {
        throw new Error("Login X meminta verifikasi 2FA/CAPTCHA.");
      }
      if (page.url().toLowerCase().includes("/login")) {
        throw new Error("Login X gagal (masih di halaman login).");
      }

      fs.mkdirSync(path.dirname(storagePath), { recursive: true });
      await context.storageState({ path: storagePath });
    } finally {
      await page.close();
    }
  }

  async _navigateXSearchViaSpa(page, query) {
    try {
      if (!page.url().includes("x.com")) {
        await page.goto("https://x.com/home", {
          waitUntil: "domcontentloaded",
          timeout: 20000,
        });
        await page.waitForTimeout(1500);
      }
      const searchBox = page.locator('input[data-testid="SearchBox_Search_Input"]').first;
      await searchBox.waitFor({ timeout: 8000 });
      await searchBox.click();
      await searchBox.fill(query);
      await searchBox.press("Enter");
      await page.waitForTimeout(1500);
      const latestTab = page
        .locator(
          '[role="tab"]:has-text("Latest"), [role="tab"]:has-text("Terbaru"), a[href*="f=live"]'
        )
        .first;
      if ((await latestTab.count()) > 0) await latestTab.click({ timeout: 3000 });
      return true;
    } catch {
      return false;
    }
  }

  async _refreshXSearchSpa(page, query) {
    try {
      const topTab = page
        .locator('[role="tab"]:has-text("Top"), [role="tab"]:has-text("Populer")')
        .first;
      const latestTab = page
        .locator(
          '[role="tab"]:has-text("Latest"), [role="tab"]:has-text("Terbaru"), a[href*="f=live"]'
        )
        .first;
      if ((await latestTab.count()) > 0) {
        if ((await topTab.count()) > 0) {
          await topTab.click({ timeout: 2000 });
          await page.waitForTimeout(250);
        }
        await latestTab.click({ timeout: 2500 });
        return true;
      }
      const searchBox = page.locator('input[data-testid="SearchBox_Search_Input"]').first;
      if ((await searchBox.count()) > 0) {
        await searchBox.click();
        await searchBox.fill(query);
        await searchBox.press("Enter");
        return true;
      }
    } catch {
      // fallback to reload
    }
    return false;
  }

  async _scrapeXLiveTab(context, targetUrl, label, rawQuery, slot) {
    const slotKey = slot.index;
    let page = this._livePages.get(slotKey);
    const isFirstLoad = !page || page.isClosed();
    if (isFirstLoad) {
      page = await context.newPage();
      this._livePages.set(slotKey, page);
      page.on("response", (response) => {
        try {
          if (response.request().isNavigationRequest()) {
            this._liveDocStatuses.push([response.status(), response.url()]);
          }
        } catch {
          // ignore
        }
        if (response.url().includes("SearchTimeline")) {
          this._liveStatuses.push(response.status());
          if (response.status() === 200) {
            this._liveResponseTasks.push(
              response
                .json()
                .then((data) => {
                  this._liveGraphqlPosts.push(
                    ...XTwitterScraper.extractFromGraphql(data)
                  );
                })
                .catch(() => {})
            );
          }
        }
      });
    }

    this._liveGraphqlPosts = [];
    this._liveResponseTasks = [];
    this._liveStatuses = [];
    this._liveDocStatuses = [];

    try {
      let waitSelMs = 4500;
      if (isFirstLoad || !page.url().includes("/search")) {
        try {
          await page.goto(targetUrl, {
            waitUntil: "domcontentloaded",
            timeout: 20000,
          });
        } catch (navErr) {
          if (String(navErr).includes("ERR_HTTP_RESPONSE_CODE_FAILURE")) {
            const spaOk = await this._navigateXSearchViaSpa(page, rawQuery);
            if (!spaOk) {
              this._rateLimitUntilMs = Date.now() + 60_000;
              throw new Error(
                `X menolak akses /search (ERR_HTTP_RESPONSE_CODE_FAILURE, doc_statuses=${JSON.stringify(
                  this._liveDocStatuses
                )}). Cooldown 60s & pakai fallback.`
              );
            }
          } else {
            throw navErr;
          }
        }
        waitSelMs = 10000;
      } else {
        const refreshed = await this._refreshXSearchSpa(page, rawQuery);
        if (!refreshed) {
          try {
            await page.reload({ waitUntil: "domcontentloaded", timeout: 15000 });
          } catch (relErr) {
            if (String(relErr).includes("ERR_HTTP_RESPONSE_CODE_FAILURE")) {
              this._rateLimitUntilMs = Date.now() + 60_000;
              throw new Error("X rate-limit saat reload (ERR_HTTP_RESPONSE_CODE_FAILURE).");
            }
            throw relErr;
          }
        }
      }

      await page
        .waitForSelector(
          'article, [data-testid="emptyState"], input[name="text"]',
          { timeout: waitSelMs }
        )
        .catch(() => {});
      await page.waitForTimeout(900);
      if (this._liveResponseTasks.length > 0) {
        await Promise.allSettled(this._liveResponseTasks);
      }

      if (this._liveStatuses.includes(429)) {
        this._rateLimitUntilMs = Date.now() + 60_000;
        console.warn("[X] Rate-limited (429); jeda 60 detik.");
        return [];
      }

      const currUrl = page.url().toLowerCase();
      if (
        currUrl.includes("/login") ||
        currUrl.includes("/i/flow/login") ||
        currUrl.includes("/account/access")
      ) {
        if (
          !this._attemptedRelogin &&
          this.settings.xUsername &&
          this.settings.xPassword
        ) {
          this._attemptedRelogin = true;
          await context.clearCookies();
          await this._loginWithCredentials(context, slot);
          await page.goto(targetUrl, { waitUntil: "domcontentloaded", timeout: 20000 });
          await page.waitForTimeout(1500);
          if (this._liveResponseTasks.length > 0) {
            await Promise.allSettled(this._liveResponseTasks);
          }
        } else {
          throw new Error("Session X ditolak/expired (redirect ke login).");
        }
      }

      let articles = await page.$$eval("article", (els) =>
        els.slice(0, 20).map((el) => {
          const textEl = el.querySelector('[data-testid="tweetText"]');
          const timeEl = el.querySelector("time");
          const statusAnchors = Array.from(el.querySelectorAll('a[href*="/status/"]'));
          const timeLink =
            statusAnchors.find((a) => /\/status\/\d+/.test(a.href)) || statusAnchors[0];
          const links = Array.from(el.querySelectorAll("a[href]")).map((a) => a.href);
          let text = textEl ? textEl.innerText : "";
          if (!text) {
            const lines = String(el.innerText || "")
              .split(/\r?\n/)
              .map((l) => l.trim())
              .filter(Boolean);
            text = lines.slice(3).join("\n") || lines.join("\n");
          }
          return {
            text,
            href: timeLink ? timeLink.href : "",
            datetime: timeEl ? timeEl.getAttribute("datetime") : "",
            timeText: timeLink ? (timeLink.innerText || "").trim() : "",
            links,
          };
        })
      );

      if (this._liveGraphqlPosts.length === 0 && articles.length === 0) {
        const topTab = page
          .locator('[role="tab"]:has-text("Top"), [role="tab"]:has-text("Populer")')
          .first;
        if ((await topTab.count()) > 0) {
          try {
            await topTab.click({ timeout: 2000 });
            await page.waitForTimeout(1800);
            if (this._liveResponseTasks.length > 0) {
              await Promise.allSettled(this._liveResponseTasks);
            }
            articles = await page.$$eval("article", (els) =>
              els.slice(0, 20).map((el) => {
                const textEl = el.querySelector('[data-testid="tweetText"]');
                const timeEl = el.querySelector("time");
                const statusAnchors = Array.from(el.querySelectorAll('a[href*="/status/"]'));
                const timeLink =
                  statusAnchors.find((a) => /\/status\/\d+/.test(a.href)) || statusAnchors[0];
                const links = Array.from(el.querySelectorAll("a[href]")).map((a) => a.href);
                let text = textEl ? textEl.innerText : "";
                if (!text) {
                  const lines = String(el.innerText || "")
                    .split(/\r?\n/)
                    .map((l) => l.trim())
                    .filter(Boolean);
                  text = lines.slice(3).join("\n") || lines.join("\n");
                }
                return {
                  text,
                  href: timeLink ? timeLink.href : "",
                  datetime: timeEl ? timeEl.getAttribute("datetime") : "",
                  timeText: timeLink ? (timeLink.innerText || "").trim() : "",
                  links,
                };
              })
            );
          } catch {
            // ignore
          }
        }
      }

      const domLinksById = new Map();
      for (const item of articles) {
        const href = String(item.href || "").split("?")[0];
        if (href.includes("/status/")) {
          const pid = href.split("/status/").pop().split("/")[0];
          domLinksById.set(pid, item.links || []);
        }
      }

      if (this._liveGraphqlPosts.length > 0) {
        const deduped = new Map();
        for (const p of this._liveGraphqlPosts) {
          deduped.set(p.postId, p);
        }
        for (const [pid, postObj] of deduped.entries()) {
          for (const dUrl of domLinksById.get(pid) || []) {
            if (!postObj.candidateUrls.includes(dUrl)) {
              postObj.candidateUrls.push(dUrl);
            }
          }
        }
        console.info(`[X] FastTab [${label}] -> ${deduped.size} tweet (GraphQL)`);
        return [...deduped.values()];
      }

      const domPosts = [];
      for (const item of articles) {
        const href = String(item.href || "").split("?")[0];
        if (!href.includes("/status/")) continue;
        const parts = href.split("/status/");
        const postId = parts[parts.length - 1].split("/")[0];
        const author = `@${parts[0].replace(/\/+$/, "").split("/").pop()}`;
        const textVal = String(item.text || "");
        const header = (textVal.split(/\r?\n/)[0] || "").slice(0, 60);
        const timeRaw = String(item.datetime || item.timeText || "").trim();
        domPosts.push({
          platform: Platform.X,
          postId,
          postUrl: href,
          author,
          text: textVal,
          candidateUrls: item.links || [],
          sourceContext: label,
          createdAt: parseSocialTimestamp(timeRaw, header),
        });
      }
      if (domPosts.length > 0) {
        console.info(`[X] FastTab [${label}] -> ${domPosts.length} tweet (DOM)`);
      } else {
        const bodyText = await page
          .innerText("body")
          .then((t) => String(t).replace(/\s+/g, " ").trim().slice(0, 180))
          .catch(() => "");
        console.warn(
          `[X] FastTab [${label}] -> 0 tweet (statuses=${JSON.stringify(
            this._liveStatuses
          )}, url=${page.url()}, text=${JSON.stringify(bodyText)})`
        );
      }
      return domPosts;
    } catch (err) {
      try {
        const currentPage = this._livePages.get(slotKey);
        if (currentPage && !currentPage.isClosed()) {
          await currentPage.close().catch(() => {});
        }
      } catch {
        // ignore
      }
      this._livePages.delete(slotKey);
      throw err;
    }
  }

  async _fetchViaPlaywright() {
    const now = Date.now();
    if (now < this._rateLimitUntilMs) return [];

    const collected = new Map();
    let attemptedAny = false;
    let lastErr = null;

    // Rotate through available session slots; a failing/empty slot is cooled down.
    for (let attempt = 0; attempt < Math.max(1, this._sessions.length); attempt += 1) {
      const slot = this._sessions.acquire();
      if (!slot) break;
      attemptedAny = true;

      let context;
      try {
        context = await this._ensurePlaywrightContext(slot);
      } catch (err) {
        this._sessions.markFailure(slot, `browser launch: ${err?.message || err}`);
        lastErr = err;
        continue;
      }

      const fastQuery = this._buildFastQuery();
      const rawQuery = this.settings.fastMode
        ? fastQuery
        : (this.settings.searchQueries || [])[this._queryCursor % Math.max(1, (this.settings.searchQueries || []).length)] || fastQuery;
      if (!this.settings.fastMode && (this.settings.searchQueries || []).length > 0) {
        this._queryCursor =
          (this._queryCursor + 1) % this.settings.searchQueries.length;
      }
      const searchUrl = `https://x.com/search?q=${encodeURIComponent(
        rawQuery
      )}&src=typed_query&f=live`;
      const slotPosts = new Map();
      let slotErr = null;
      try {
        for (const p of await this._scrapeXLiveTab(
          context,
          searchUrl,
          `fast:${rawQuery}`,
          rawQuery,
          slot
        )) {
          slotPosts.set(p.postId, p);
        }
      } catch (err) {
        slotErr = err;
      }

      const hasDisplay = Boolean(process.env.DISPLAY || process.env.WAYLAND_DISPLAY);
      if (
        slotPosts.size === 0 &&
        !this._forceHeaded &&
        this.settings.playwrightHeadless &&
        hasDisplay
      ) {
        console.warn(
          "[X] Mode headless mengembalikan 0 tweet / ditolak; beralih otomatis ke Chromium desktop non-headless..."
        );
        this._forceHeaded = true;
        this._rateLimitUntilMs = 0;
        await this._resetPlaywrightBrowser(slot);
        try {
          context = await this._ensurePlaywrightContext(slot);
          for (const p of await this._scrapeXLiveTab(
            context,
            searchUrl,
            `fast:${rawQuery}`,
            rawQuery,
            slot
          )) {
            slotPosts.set(p.postId, p);
          }
          slotErr = null;
        } catch (headedErr) {
          slotErr = headedErr;
        }
      }

      if (slotPosts.size > 0) {
        for (const [id, post] of slotPosts.entries()) collected.set(id, post);
        this._sessions.markSuccess(slot);
        break;
      }

      if (slotErr) {
        const reason = String(slotErr?.message || slotErr);
        const lower = reason.toLowerCase();
        const cooldown = ["429", "rate limit", "rate-limit", "login", "captcha", "blocked"].some(
          (kw) => lower.includes(kw)
        )
          ? 600
          : null;
        this._sessions.markFailure(slot, reason, cooldown);
        lastErr = slotErr;
      } else {
        this._sessions.recordEmpty(slot, "0 tweet", 2);
        console.warn(`[X] Sesi ${slot.label} mengembalikan 0 tweet.`);
      }
    }

    if (collected.size > 0) return [...collected.values()];

    if (!attemptedAny) {
      if (this._sessions.allCooling()) {
        console.info(
          `[X] Semua sesi sedang cooldown (${this._sessions.statusSummary()}); scan dilewati.`
        );
      }
      return [];
    }

    if (this.settings.webSearchFallback) {
      const errorText = lastErr ? String(lastErr?.message || lastErr) : "0 tweet";
      console.warn(
        `[X] Playwright gagal (${errorText}); beralih ke Web Index Fallback.`
      );
      for (const p of await this._fallback.fetch(
        this.settings.searchQueries,
        this.settings.requestTimeoutSeconds * 1000
      )) {
        collected.set(p.postId, p);
      }
      return [...collected.values()];
    }
    if (lastErr) throw lastErr;
    if (this.settings.fastMode) {
      throw new Error("X Playwright mengembalikan 0 tweet tanpa fallback");
    }
    return [];
  }

  async fetchRecentPosts() {
    const [ready] = this.statusSummary();
    if (!ready) return [];

    let posts = [];
    const hasPwCreds = this._poolReady();

    if (this.settings.xBearerToken) {
      posts = await this._fetchViaApiV2();
    } else if (hasPwCreds && !this._playwrightUnavailable) {
      try {
        posts = await this._fetchViaPlaywright();
      } catch (err) {
        const msg = String(err?.message || err);
        if (
          msg.includes("Playwright Chromium/Chrome tidak ditemukan") ||
          msg.includes("Cannot find module") ||
          msg.includes("ERR_MODULE_NOT_FOUND") ||
          msg.includes("Executable doesn't exist") ||
          msg.includes("missing dependencies")
        ) {
          this._playwrightUnavailable = true;
          console.warn(
            `[X] Browser Playwright tidak tersedia di container ini (${msg.split("\n")[0]}); beralih ke Web Fallback.`
          );
          posts = this.settings.webSearchFallback
            ? await this._fallback.fetch(
                this.settings.searchQueries,
                this.settings.requestTimeoutSeconds * 1000
              )
            : [];
        } else {
          throw err;
        }
      }
    } else if (this.settings.xNitterBaseUrl) {
      posts = await this._fetchViaNitterRss();
    } else if (this.settings.webSearchFallback) {
      posts = await this._fallback.fetch(
        this.settings.searchQueries,
        this.settings.requestTimeoutSeconds * 1000
      );
    }

    if (this.settings.resolveShortUrls && posts.length > 0) {
      await resolvePostShortUrls(posts);
    }
    return posts;
  }

  async close() {
    await this._resetPlaywrightBrowser();
  }
}
