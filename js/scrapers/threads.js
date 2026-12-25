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

export class ThreadsScraper {
  constructor(settings) {
    this.settings = settings;
    this.platform = Platform.THREADS;
    this._browser = null;
    this._context = null;
    this._livePages = new Map();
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

  async _ensurePlaywrightContext() {
    if (this._context) return this._context;
    this._browser = await launchPlaywrightBrowser(this.settings);
    const hasState = fs.existsSync(this.settings.threadsStorageStatePath);
    this._context = await this._browser.newContext({
      ...(hasState ? { storageState: this.settings.threadsStorageStatePath } : {}),
      viewport: { width: 1280, height: 900 },
      userAgent: DESKTOP_CHROME_UA,
    });
    await this._context.addInitScript(() => {
      Object.defineProperty(navigator, "webdriver", { get: () => undefined });
    });

    if (!hasState) {
      if (this.settings.threadsSessionid) {
        const cookies = [];
        for (const domain of [".threads.com", ".threads.net"]) {
          cookies.push({
            name: "sessionid",
            value: this.settings.threadsSessionid,
            domain,
            path: "/",
            httpOnly: true,
            secure: true,
            sameSite: "None",
          });
          if (this.settings.threadsCsrftoken) {
            cookies.push({
              name: "csrftoken",
              value: this.settings.threadsCsrftoken,
              domain,
              path: "/",
              secure: true,
              sameSite: "Lax",
            });
          }
          if (this.settings.threadsDsUserId) {
            cookies.push({
              name: "ds_user_id",
              value: this.settings.threadsDsUserId,
              domain,
              path: "/",
              secure: true,
              sameSite: "Lax",
            });
          }
        }
        await this._context.addCookies(cookies);
      } else if (this.settings.threadsUsername && this.settings.threadsPassword) {
        await this._loginWithCredentials(this._context);
      }
    }
    return this._context;
  }

  async _loginWithCredentials(context) {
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
      await userInput.fill(this.settings.threadsUsername || "");

      const pwdInput = page
        .locator('input[type="password"], input[name="password"]')
        .first;
      await pwdInput.waitFor({ timeout: 10000 });
      await pwdInput.fill(this.settings.threadsPassword || "");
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

      fs.mkdirSync(path.dirname(this.settings.threadsStorageStatePath), {
        recursive: true,
      });
      await context.storageState({ path: this.settings.threadsStorageStatePath });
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

  async _fetchViaPlaywright() {
    const now = Date.now();
    const context = await this._ensurePlaywrightContext();
    const collected = new Map();
    const queries = this._buildThreadsQueries();

    if (queries.length > 0) {
      const fastQueries = queries.filter((q) => q.includes("/") || q.includes(".")).slice(0, 2);
      const pool = fastQueries.length > 0 ? fastQueries : queries.slice(0, 2);
      const query = pool[this._queryCursor % pool.length];
      this._queryCursor = (this._queryCursor + 1) % pool.length;

      let page = this._livePages.get(query);
      const isFirst = !page || page.isClosed();
      if (isFirst) {
        page = await context.newPage();
        this._livePages.set(query, page);
      }

      const targetUrl = `https://www.threads.com/search?q=${encodeURIComponent(
        query
      )}&serp_type=recent`;
      try {
        const posts = await this._scrapeThreadsPage(
          page,
          targetUrl,
          `fast:${query}`,
          true,
          isFirst
        );
        const newest = posts
          .map((p) => p.createdAt)
          .filter(Boolean)
          .sort((a, b) => b.getTime() - a.getTime())[0];
        console.info(
          `[Threads] FastTab [${query}] -> ${posts.length} post (terbaru=${
            newest ? newest.toISOString() : "unknown"
          })`
        );
        for (const p of posts) collected.set(p.postId, p);
      } catch (err) {
        if (!page.isClosed()) await page.close().catch(() => {});
        this._livePages.delete(query);
        throw err;
      }
    }

    const runSecondary =
      !this.settings.fastMode ||
      now - this._lastSecondaryMs >= this.settings.secondaryScanIntervalSeconds * 1000;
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
        } finally {
          await pPage.close().catch(() => {});
        }
      }
    }

    return [...collected.values()];
  }

  async fetchRecentPosts() {
    const [ready] = this.statusSummary();
    if (!ready) return [];

    let posts = [];
    const hasPwCreds =
      fs.existsSync(this.settings.threadsStorageStatePath) ||
      this.settings.threadsSessionid ||
      (this.settings.threadsUsername && this.settings.threadsPassword);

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
    for (const p of this._livePages.values()) {
      if (!p.isClosed()) await p.close().catch(() => {});
    }
    this._livePages.clear();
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
