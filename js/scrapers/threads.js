import fs from "node:fs";
import path from "node:path";
import { parseSocialTimestamp } from "../extractor.js";
import { Platform } from "../models.js";
import {
  DESKTOP_CHROME_UA,
  launchPlaywrightBrowser,
  resolvePostShortUrls,
} from "./base.js";
import { WebIndexFallback } from "./web_fallback.js";
import { SessionPool } from "./session_pool.js";

export class ThreadsScraper {
  constructor(settings) {
    this.settings = settings;
    this.platform = Platform.THREADS;
    this._slotBrowsers = new Map();
    this._slotContexts = new Map();
    this._livePages = new Map();
    this._sessions = new SessionPool(
      this._buildSessionEntries(),
      this.settings.threadsProxies || [],
      this.settings.sessionCooldownSeconds || 300
    );
    this._lastSecondaryMs = 0;
    this._queryCursor = 0;
    this._playwrightUnavailable = false;
    this._fallback = new WebIndexFallback(Platform.THREADS);
  }

  statusSummary() {
    if (!this.settings.threadsEnabled) return [false, "Dinonaktifkan di .env"];
    if (this.settings.threadsAccessToken) {
      return [true, "Aktif (Threads Graph API)"];
    }
    if (this.settings.threadsSessions?.length && this._sessions.length > 0) {
      return [
        true,
        `Aktif (Playwright pool: ${this._sessions.length} sesi; ${this._sessions.statusSummary()})`,
      ];
    }
    if (fs.existsSync(this.settings.threadsStorageStatePath)) {
      return [
        true,
        `Aktif (Playwright session: ${this.settings.threadsStorageStatePath})`,
      ];
    }
    if (this.settings.threadsSessionid) {
      return [true, "Aktif (Playwright via THREADS_SESSIONID cookie)"];
    }
    if (this.settings.threadsUsername && this.settings.threadsPassword) {
      return [true, "Aktif (Playwright via THREADS_USERNAME login)"];
    }
    if (this.settings.webSearchFallback) {
      return [
        true,
        "Mode Fallback (Web Index — isi THREADS_ACCESS_TOKEN atau jalankan di environment Chrome untuk live)",
      ];
    }
    return [false, "Belum dikonfigurasi"];
  }

  async _fetchViaApi() {
    const queries = this.settings.searchQueries || [];
    if (queries.length === 0) return [];
    const query = queries[this._queryCursor % queries.length];
    this._queryCursor = (this._queryCursor + 1) % queries.length;

    const u = new URL("https://graph.threads.net/v1.0/keyword_search");
    u.searchParams.set("q", query);
    u.searchParams.set("search_type", "RECENT");
    u.searchParams.set("fields", "id,text,permalink,timestamp,username");
    u.searchParams.set("access_token", this.settings.threadsAccessToken);

    const resp = await fetch(u, {
      signal: AbortSignal.timeout(this.settings.requestTimeoutSeconds * 1000),
    });
    if (!resp.ok) throw new Error(`Threads API HTTP ${resp.status}`);
    const payload = await resp.json();

    const posts = [];
    for (const item of payload?.data || []) {
      const postId = String(item.id || "").trim();
      const permalink = String(item.permalink || "").trim();
      if (!postId || !permalink) continue;
      const username = String(item.username || "unknown").replace(/^@/, "");
      posts.push({
        platform: Platform.THREADS,
        postId,
        postUrl: permalink,
        author: `@${username}`,
        text: String(item.text || ""),
        candidateUrls: [],
        createdAt: item.timestamp ? parseSocialTimestamp(item.timestamp) : null,
      });
    }
    return posts;
  }

  _buildSessionEntries() {
    const configured = Array.isArray(this.settings.threadsSessions)
      ? this.settings.threadsSessions
      : [];
    const legacy = configured.length === 0;
    const rawList = legacy ? [{}] : configured;
    const entries = [];
    for (let idx = 0; idx < rawList.length; idx += 1) {
      const raw = rawList[idx];
      if (!raw || typeof raw !== "object") continue;
      let sessionid;
      let csrftoken;
      let dsUserId;
      let username;
      let password;
      let storagePath;
      if (legacy) {
        sessionid = this.settings.threadsSessionid;
        csrftoken = this.settings.threadsCsrftoken;
        dsUserId = this.settings.threadsDsUserId;
        username = this.settings.threadsUsername;
        password = this.settings.threadsPassword;
        storagePath = this.settings.threadsStorageStatePath;
      } else {
        sessionid = raw.sessionid || raw.threads_sessionid;
        csrftoken = raw.csrftoken || raw.threads_csrftoken;
        dsUserId = raw.ds_user_id || raw.threads_ds_user_id;
        username = raw.username || raw.threads_username;
        password = raw.password || raw.threads_password;
        const pathRaw = raw.storage_state_path || raw.path;
        storagePath = pathRaw
          ? String(pathRaw)
          : `auth_states/threads_session_${idx + 1}.json`;
      }
      entries.push({
        label: String(raw.label || `threads-${idx + 1}`),
        sessionid: String(sessionid || "").trim() || null,
        csrftoken: String(csrftoken || "").trim() || null,
        ds_user_id: String(dsUserId || "").trim() || null,
        username: String(username || "").trim() || null,
        password: String(password || "").trim() || null,
        storage_state_path: String(storagePath),
      });
    }
    return entries;
  }

  _poolReady() {
    if (!this.settings.threadsSessions?.length) {
      return Boolean(
        fs.existsSync(this.settings.threadsStorageStatePath) ||
          this.settings.threadsSessionid ||
          (this.settings.threadsUsername && this.settings.threadsPassword)
      );
    }
    return this._sessions.slots.some(
      (slot) =>
        Boolean(slot.data.sessionid) ||
        Boolean(slot.data.username && slot.data.password) ||
        fs.existsSync(String(slot.data.storage_state_path || ""))
    );
  }

  async _resetPlaywrightBrowser(slot = null) {
    const slots = slot ? [slot] : [...this._sessions.slots];
    for (const item of slots) {
      const idx = item.index;
      for (const key of [...this._livePages.keys()]) {
        if (!key.startsWith(`${idx}::`)) continue;
        const page = this._livePages.get(key);
        this._livePages.delete(key);
        if (page && !page.isClosed()) {
          await page.close().catch(() => {});
        }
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
    const browser = await launchPlaywrightBrowser(
      this.settings,
      null,
      slot.proxyConfig || null
    );
    const storagePath = String(slot.data.storage_state_path || "");
    const hasState = Boolean(storagePath) && fs.existsSync(storagePath);
    const context = await browser.newContext({
      ...(hasState ? { storageState: storagePath } : {}),
      viewport: { width: 1280, height: 900 },
      userAgent: DESKTOP_CHROME_UA,
    });
    await context.addInitScript(() => {
      Object.defineProperty(navigator, "webdriver", { get: () => undefined });
    });

    if (!hasState) {
      if (slot.data.sessionid) {
        const cookies = [];
        for (const domain of [".threads.com", ".threads.net"]) {
          cookies.push({
            name: "sessionid",
            value: slot.data.sessionid,
            domain,
            path: "/",
            httpOnly: true,
            secure: true,
            sameSite: "None",
          });
          if (slot.data.csrftoken) {
            cookies.push({
              name: "csrftoken",
              value: slot.data.csrftoken,
              domain,
              path: "/",
              secure: true,
              sameSite: "Lax",
            });
          }
          if (slot.data.ds_user_id) {
            cookies.push({
              name: "ds_user_id",
              value: slot.data.ds_user_id,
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
    const username = data.username || this.settings.threadsUsername || "";
    const password = data.password || this.settings.threadsPassword || "";
    const storagePath = String(
      data.storage_state_path || this.settings.threadsStorageStatePath
    );
    const page = await context.newPage();
    try {
      await page.goto("https://www.threads.com/login", {
        waitUntil: "domcontentloaded",
        timeout: 25000,
      });
      const userInput = page
        .locator(
          'input[placeholder*="Username"], input[placeholder*="phone"], input[name="username"]'
        )
        .first;
      await userInput.waitFor({ timeout: 15000 });
      await userInput.fill(username);

      const pwdInput = page
        .locator('input[type="password"], input[name="password"]')
        .first;
      await pwdInput.waitFor({ timeout: 10000 });
      await pwdInput.fill(password);
      await pwdInput.press("Enter");
      await page.waitForTimeout(5000);

      const bodyAfter = (await page.innerText("body")).toLowerCase();
      if (
        ["two-factor", "security code", "captcha", "confirm you're human"].some((kw) =>
          bodyAfter.includes(kw)
        )
      ) {
        throw new Error(
          "Login Threads meminta verifikasi 2FA/CAPTCHA. Gunakan cookie THREADS_SESSIONID."
        );
      }
      if (page.url().toLowerCase().includes("/login")) {
        throw new Error("Login Threads gagal (masih di halaman login).");
      }

      fs.mkdirSync(path.dirname(storagePath), { recursive: true });
      await context.storageState({ path: storagePath });
    } finally {
      await page.close();
    }
  }

  async _scrapeThreadsPage(page, targetUrl, label, ensureRecent = false, isFirst = true) {
    if (isFirst) {
      await page.goto(targetUrl, { waitUntil: "domcontentloaded", timeout: 20000 });
    } else {
      await page.reload({ waitUntil: "domcontentloaded", timeout: 15000 });
    }
    await page
      .waitForSelector('a[href*="/post/"]', { timeout: isFirst ? 9000 : 4500 })
      .catch(() => {});

    if (page.url().toLowerCase().includes("/login")) {
      throw new Error("Session Threads kedaluwarsa (redirect ke login).");
    }

    if (ensureRecent) {
      const topTab = page.getByRole("tab", { name: /^(Top|Populer|Teratas)$/i }).first;
      const candidates = [
        page.getByRole("tab", { name: /^(Recent|Terbaru)$/i }).first,
        page.locator('a[href*="serp_type=recent"], a[href*="filter=recent"]').first,
        page.getByText("Recent", { exact: true }).first,
        page.getByText("Terbaru", { exact: true }).first,
      ];
      for (const tabLoc of candidates) {
        try {
          if ((await tabLoc.count()) > 0) {
            const selected = await tabLoc.getAttribute("aria-selected");
            if (!isFirst && (await topTab.count()) > 0) {
              await topTab.click({ timeout: 2000 });
              await page.waitForTimeout(300);
              await tabLoc.click({ timeout: 2500 });
              await page.waitForTimeout(1600);
            } else if (selected !== "true") {
              await tabLoc.click({ timeout: 2500 });
              await page.waitForTimeout(1600);
            }
            break;
          }
        } catch {
          continue;
        }
      }
    }

    await page.evaluate(() => window.scrollBy(0, 1400)).catch(() => {});
    await page.waitForTimeout(600);
    const cards = await page.$$eval('a[href*="/post/"]', (anchors) => {
      const seen = new Set();
      const results = [];
      for (const a of anchors) {
        const href = (a.href || "").split("?")[0];
        if (!href || seen.has(href)) continue;
        seen.add(href);
        const container =
          a.closest('div[data-pressable-container="true"]') ||
          a.closest("article") ||
          a.parentElement?.parentElement?.parentElement;
        if (!container) continue;
        const timeEl =
          container.querySelector("time") ||
          container.parentElement?.querySelector("time");
        const links = Array.from(container.querySelectorAll("a[href]")).map(
          (x) => x.href
        );
        results.push({
          href,
          text: container.innerText || "",
          datetime: timeEl ? timeEl.getAttribute("datetime") || "" : "",
          timeText: timeEl ? timeEl.innerText || timeEl.textContent || "" : "",
          links,
        });
        if (results.length >= 30) break;
      }
      return results;
    });

    const posts = [];
    for (const card of cards) {
      const href = String(card.href || "").trim();
      if (!href.includes("/post/")) continue;
      const postId = href.replace(/\/+$/, "").split("/").pop();
      const author = href.includes("/@")
        ? `@${href.split("/@")[1].split("/")[0]}`
        : "unknown";
      const text = String(card.text || "");
      const header = (text.split(/\r?\n/)[0] || "").slice(0, 60);
      posts.push({
        platform: Platform.THREADS,
        postId,
        postUrl: href,
        author,
        text,
        candidateUrls: card.links || [],
        sourceContext: label,
        createdAt: parseSocialTimestamp(
          card.datetime || "",
          `${card.timeText || ""} ${header}`.trim()
        ),
      });
    }
    return posts;
  }

  _buildThreadsQueries() {
    const cleaned = [];
    const seen = new Set();
    for (const q of this.settings.searchQueries || []) {
      const raw = String(q || "").trim();
      if (!raw) continue;
      let norm = raw;
      if (/^https?:\/\//i.test(raw) || (raw.includes("/") && raw.includes("."))) {
        norm = raw
          .replace(/^https?:\/\//i, "")
          .replace(/^www\./i, "")
          .replace(/\/+$/, "");
      }
      if (norm && !seen.has(norm)) {
        seen.add(norm);
        cleaned.push(norm);
      }
    }
    return cleaned.length > 0 ? cleaned : ["claude.ai/referral"];
  }

  _threadsQueryPool() {
    const pool = this._buildThreadsQueries();
    if (pool.join(" ").toLowerCase().includes("claude")) {
      for (const extra of [
        "claude referral",
        "claude guest pass",
        "claude invite",
      ]) {
        if (!pool.includes(extra)) pool.push(extra);
      }
    }
    return pool;
  }

  async _fetchViaPlaywright() {
    const now = Date.now();
    const collected = new Map();
    let lastErr = null;
    let attemptedAny = false;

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

      const slotPosts = new Map();
      let slotErr = null;
      const queries = this._threadsQueryPool();
      if (queries.length > 0) {
        const query = queries[this._queryCursor % queries.length];
        this._queryCursor = (this._queryCursor + 1) % queries.length;
        const targetUrl = `https://www.threads.com/search?q=${encodeURIComponent(
          query
        )}&serp_type=recent`;
        try {
          let posts;
          if (this.settings.fastMode) {
            const key = `${slot.index}::${query}`;
            let page = this._livePages.get(key);
            const isFirst = !page || page.isClosed();
            if (isFirst) {
              page = await context.newPage();
              this._livePages.set(key, page);
            }
            try {
              posts = await this._scrapeThreadsPage(
                page,
                targetUrl,
                `fast:${query}`,
                true,
                isFirst
              );
            } catch (err) {
              if (page && !page.isClosed()) await page.close().catch(() => {});
              this._livePages.delete(key);
              throw err;
            }
          } else {
            const page = await context.newPage();
            try {
              posts = await this._scrapeThreadsPage(
                page,
                targetUrl,
                `search:${query}`,
                true,
                true
              );
            } finally {
              await page.close().catch(() => {});
            }
          }
          for (const p of posts) slotPosts.set(p.postId, p);
          if (this.settings.fastMode) {
            const newest = posts
              .map((p) => p.createdAt)
              .filter(Boolean)
              .sort((a, b) => b.getTime() - a.getTime())[0];
            console.info(
              `[Threads] FastTab [${query}] -> ${posts.length} post (terbaru=${
                newest ? newest.toISOString() : "unknown"
              })`
            );
          }
        } catch (err) {
          slotErr = err;
        }
      }

      if (slotPosts.size > 0) {
        for (const [id, post] of slotPosts.entries()) collected.set(id, post);
        this._sessions.markSuccess(slot);
        const runSecondary =
          !this.settings.fastMode ||
          now - this._lastSecondaryMs >=
            this.settings.secondaryScanIntervalSeconds * 1000;
        if (runSecondary) {
          this._lastSecondaryMs = now;
          if (this.settings.threadsScanHome) {
            const homePage = await context.newPage();
            try {
              for (const p of await this._scrapeThreadsPage(
                homePage,
                "https://www.threads.com/",
                "home",
                false,
                true
              )) {
                collected.set(p.postId, p);
              }
            } catch (err) {
              console.warn(`[Threads] Home scan skipped: ${err?.message || err}`);
            } finally {
              await homePage.close().catch(() => {});
            }
          }
          for (const handle of this.settings.threadsWatchProfiles.slice(0, 3)) {
            const pPage = await context.newPage();
            try {
              for (const p of await this._scrapeThreadsPage(
                pPage,
                `https://www.threads.com/@${handle}`,
                `@${handle}`,
                false,
                true
              )) {
                collected.set(p.postId, p);
              }
            } catch (err) {
              console.warn(
                `[Threads] Profile @${handle} scan skipped: ${err?.message || err}`
              );
            } finally {
              await pPage.close().catch(() => {});
            }
          }
        }
        return [...collected.values()];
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
        this._sessions.recordEmpty(slot, "0 post", 2);
        console.warn(`[Threads] Sesi ${slot.label} mengembalikan 0 post.`);
      }
    }

    if (!attemptedAny) {
      if (this._sessions.allCooling()) {
        console.info(
          `[Threads] Semua sesi sedang cooldown (${this._sessions.statusSummary()}); scan dilewati.`
        );
      }
      return [];
    }
    if (lastErr) throw lastErr;
    return [];
  }

  async fetchRecentPosts() {
    const [ready] = this.statusSummary();
    if (!ready) return [];

    let posts = [];
    const hasPwCreds = this._poolReady();

    if (this.settings.threadsAccessToken) {
      posts = await this._fetchViaApi();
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
            `[Threads] Browser Playwright tidak tersedia di container ini (${msg.split("\n")[0]}); beralih ke Web Fallback.`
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
