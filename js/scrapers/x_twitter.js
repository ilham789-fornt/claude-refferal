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

export class XTwitterScraper {
  constructor(settings) {
    this.settings = settings;
    this.platform = Platform.X;
    this._browser = null;
    this._context = null;
    this._livePage = null;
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
    if (queries.length === 0) return "https://claude.ai/referral";
    const terms = [];
    const seen = new Set();

    for (const q of queries.slice(0, 3)) {
      const stripped = String(q || "").trim();
      if (!stripped) continue;
      if (/^https?:\/\//i.test(stripped) || (stripped.includes("/") && stripped.includes("."))) {
        const noTrail = stripped.replace(/\/+$/, "");
        const hostPath = noTrail
          .replace(/^https?:\/\//i, "")
          .replace(/^www\./i, "");
        for (const cand of [`https://${hostPath}`, hostPath]) {
          if (!seen.has(cand)) {
            seen.add(cand);
            terms.push(cand);
          }
        }
      } else if (!seen.has(stripped)) {
        seen.add(stripped);
        terms.push(stripped);
      }
    }
    if (terms.length === 0) return "https://claude.ai/referral";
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

  async _resetPlaywrightBrowser() {
    if (this._livePage && !this._livePage.isClosed()) {
      await this._livePage.close().catch(() => {});
    }
    this._livePage = null;
    if (this._context) {
      await this._context.close().catch(() => {});
    }
    this._context = null;
    if (this._browser) {
      await this._browser.close().catch(() => {});
    }
    this._browser = null;
  }

  async _ensurePlaywrightContext() {
    if (this._context) return this._context;
    const headlessOverride = this._forceHeaded ? false : null;
    this._browser = await launchPlaywrightBrowser(this.settings, headlessOverride);
    const hasState = fs.existsSync(this.settings.xStorageStatePath);
    this._context = await this._browser.newContext({
      ...(hasState ? { storageState: this.settings.xStorageStatePath } : {}),
      viewport: { width: 1280, height: 900 },
      locale: "en-US",
      userAgent: DESKTOP_CHROME_UA,
    });
    await this._context.addInitScript(() => {
      Object.defineProperty(navigator, "webdriver", { get: () => undefined });
    });

    if (!hasState) {
      if (this.settings.xAuthToken) {
        const cookies = [];
        for (const domain of [".x.com", ".twitter.com"]) {
          cookies.push({
            name: "auth_token",
            value: this.settings.xAuthToken,
            domain,
            path: "/",
            httpOnly: true,
            secure: true,
            sameSite: "None",
          });
          if (this.settings.xCt0) {
            cookies.push({
              name: "ct0",
              value: this.settings.xCt0,
              domain,
              path: "/",
              secure: true,
              sameSite: "Lax",
            });
          }
        }
        await this._context.addCookies(cookies);
      } else if (this.settings.xUsername && this.settings.xPassword) {
        await this._loginWithCredentials(this._context);
      }
    }
    return this._context;
  }

  async _loginWithCredentials(context) {
    const page = await context.newPage();
    try {
      await page.goto("https://x.com/i/flow/login", {
        waitUntil: "domcontentloaded",
        timeout: 25000,
      });
      const userInput = page.locator('input[autocomplete="username"]');
      await userInput.waitFor({ timeout: 15000 });
      await userInput.fill(this.settings.xUsername || "");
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
        await altInput.fill(this.settings.xEmail || this.settings.xUsername || "");
        await altInput.press("Enter");
        await page.waitForTimeout(2000);
      }

      const pwdInput = page.locator('input[name="password"]');
      await pwdInput.waitFor({ timeout: 12000 });
      await pwdInput.fill(this.settings.xPassword || "");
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

      fs.mkdirSync(path.dirname(this.settings.xStorageStatePath), { recursive: true });
      await context.storageState({ path: this.settings.xStorageStatePath });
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

  async _scrapeXLiveTab(context, targetUrl, label, rawQuery) {
    const isFirstLoad = !this._livePage || this._livePage.isClosed();
    if (isFirstLoad) {
      this._livePage = await context.newPage();
      this._livePage.on("response", (response) => {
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

    const page = this._livePage;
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
          'article[data-testid="tweet"], [data-testid="emptyState"], input[name="text"]',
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
          await this._loginWithCredentials(context);
          await page.goto(targetUrl, { waitUntil: "domcontentloaded", timeout: 20000 });
          await page.waitForTimeout(1500);
          if (this._liveResponseTasks.length > 0) {
            await Promise.allSettled(this._liveResponseTasks);
          }
        } else {
          throw new Error("Session X ditolak/expired (redirect ke login).");
        }
      }

      let articles = await page.$$eval('article[data-testid="tweet"]', (els) =>
        els.slice(0, 20).map((el) => {
          const textEl = el.querySelector('[data-testid="tweetText"]');
          const timeEl = el.querySelector("time");
          const timeLink = el.querySelector('a[href*="/status/"]');
          const links = Array.from(el.querySelectorAll("a[href]")).map((a) => a.href);
          return {
            text: textEl ? textEl.innerText : el.innerText,
            href: timeLink ? timeLink.href : "",
            datetime: timeEl ? timeEl.getAttribute("datetime") : "",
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
            articles = await page.$$eval('article[data-testid="tweet"]', (els) =>
              els.slice(0, 20).map((el) => {
                const textEl = el.querySelector('[data-testid="tweetText"]');
                const timeEl = el.querySelector("time");
                const timeLink = el.querySelector('a[href*="/status/"]');
                const links = Array.from(el.querySelectorAll("a[href]")).map((a) => a.href);
                return {
                  text: textEl ? textEl.innerText : el.innerText,
                  href: timeLink ? timeLink.href : "",
                  datetime: timeEl ? timeEl.getAttribute("datetime") : "",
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
        domPosts.push({
          platform: Platform.X,
          postId,
          postUrl: href,
          author,
          text: textVal,
          candidateUrls: item.links || [],
          sourceContext: label,
          createdAt: parseSocialTimestamp(item.datetime || "", header),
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
      if (this._livePage && !this._livePage.isClosed()) {
        await this._livePage.close().catch(() => {});
      }
      this._livePage = null;
      throw err;
    }
  }

  async _fetchViaPlaywright() {
    const now = Date.now();
    if (now < this._rateLimitUntilMs) return [];

    const context = await this._ensurePlaywrightContext();
    const collected = new Map();
    const fastQuery = this._buildFastQuery();
    const searchUrl = `https://x.com/search?q=${encodeURIComponent(
      fastQuery
    )}&src=typed_query&f=live`;

    try {
      for (const p of await this._scrapeXLiveTab(
        context,
        searchUrl,
        `fast:${fastQuery}`,
        fastQuery
      )) {
        collected.set(p.postId, p);
      }
    } catch (err) {
      let activeErr = err;
      if (String(err?.message || err).includes("ERR_HTTP_RESPONSE_CODE_FAILURE")) {
        const hasDisplay = Boolean(
          process.env.DISPLAY || process.env.WAYLAND_DISPLAY
        );
        if (!this._forceHeaded && this.settings.playwrightHeadless && hasDisplay) {
          console.warn(
            "[X] Mode headless ditolak (403); beralih otomatis ke Chromium desktop non-headless..."
          );
          this._forceHeaded = true;
          this._rateLimitUntilMs = 0;
          await this._resetPlaywrightBrowser();
          const headedCtx = await this._ensurePlaywrightContext();
          try {
            for (const p of await this._scrapeXLiveTab(
              headedCtx,
              searchUrl,
              `fast:${fastQuery}`,
              fastQuery
            )) {
              collected.set(p.postId, p);
            }
            return [...collected.values()];
          } catch (headedErr) {
            activeErr = headedErr;
          }
        }
        if (this.settings.webSearchFallback) {
          console.warn(`[X] Cooldown / fallback ke Web Index: ${activeErr.message}`);
          for (const p of await this._fallback.fetch(
            this.settings.searchQueries,
            this.settings.requestTimeoutSeconds * 1000
          )) {
            collected.set(p.postId, p);
          }
        } else {
          throw activeErr;
        }
      } else {
        throw err;
      }
    }
    return [...collected.values()];
  }

  async fetchRecentPosts() {
    const [ready] = this.statusSummary();
    if (!ready) return [];

    let posts = [];
    const hasPwCreds =
      fs.existsSync(this.settings.xStorageStatePath) ||
      this.settings.xAuthToken ||
      (this.settings.xUsername && this.settings.xPassword);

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
    if (this._livePage && !this._livePage.isClosed()) {
      await this._livePage.close().catch(() => {});
      this._livePage = null;
    }
    if (this._context) {
      await this._context.close().catch(() => {});
      this._context = null;
    }
    if (this._browser) {
      await this._browser.close().catch(() => {});
      this._browser = null;
    }
  }
}
