import { parseSocialTimestamp } from "../extractor.js";
import { Platform } from "../models.js";
import { decodeHtmlEntities, launchPlaywrightBrowser, resolvePostShortUrls } from "./base.js";
import { unwrapBingUrl } from "./web_fallback.js";

const HREF_RE = /href=["']([^"']+)["']/gi;

export class RedditScraper {
  constructor(settings) {
    this.settings = settings;
    this.platform = Platform.REDDIT;
    this._oauthToken = null;
    this._oauthExpiresAtMs = 0;
    this._cooldownUntilMs = 0;
    this._jsonBlockedUntilMs = 0;
    this._rssBlockedUntilMs = 0;
    this._subRssUnsupported = false;
    this._mirrorCooldownUntilMs = 0;
    this._disabledMirrors = new Map();
    this._browser = null;
    this._context = null;
    this._playwrightUnavailable = false;
    this._lastFetchMs = 0;
    this._queryCursor = 0;
    this._activeMode =
      settings.redditClientId && settings.redditClientSecret
        ? "Reddit OAuth API"
        : "Reddit Public JSON / Fallback";
  }

  statusSummary() {
    if (!this.settings.redditEnabled) {
      return [false, "Dinonaktifkan di .env"];
    }
    return [true, `Aktif (${this._activeMode})`];
  }

  static submissionToPost(item) {
    const postId = String(item?.id || "").trim();
    const permalink = String(item?.permalink || "").trim();
    if (!postId) return null;

    let postUrl = "";
    if (permalink) {
      postUrl = permalink.startsWith("http")
        ? permalink
        : `https://www.reddit.com${permalink}`;
    } else {
      const subRaw = String(item?.subreddit || "").trim();
      if (!subRaw) return null;
      postUrl = `https://www.reddit.com/r/${subRaw}/comments/${postId}/`;
    }

    const title = String(item?.title || "").trim();
    const selftext = String(item?.selftext || "").trim();
    const combinedText = selftext ? `${title}\n${selftext}`.trim() : title;

    const candidateUrls = [];
    for (const key of ["url_overridden_by_dest", "url"]) {
      const val = String(item?.[key] || "").trim();
      if (val && !val.includes("reddit.com")) candidateUrls.push(val);
    }

    const sub = String(item?.subreddit || "").trim();
    const author = String(item?.author || "unknown").trim();
    const createdUtc = item?.created_utc;
    const createdAt = createdUtc ? new Date(Number(createdUtc) * 1000) : null;

    return {
      platform: Platform.REDDIT,
      postId,
      postUrl,
      author: author.startsWith("u/") ? author : `u/${author}`,
      text: combinedText,
      candidateUrls,
      sourceContext: sub ? `r/${sub}` : "",
      createdAt: createdAt && !Number.isNaN(createdAt.getTime()) ? createdAt : null,
    };
  }

  static parseListingPayload(payload) {
    const posts = [];
    const children = payload?.data?.children || [];
    for (const child of children) {
      const post = RedditScraper.submissionToPost(child?.data);
      if (post) posts.push(post);
    }
    return posts;
  }

  static parseMirrorSubmissions(payload) {
    const posts = [];
    for (const item of payload?.data || []) {
      if (item && typeof item === "object") {
        const post = RedditScraper.submissionToPost(item);
        if (post) posts.push(post);
      }
    }
    return posts;
  }

  static parseRedditRssXml(xmlText) {
    const posts = [];
    const entryRe = /<entry\b[^>]*>([\s\S]*?)<\/entry>/gi;
    let m;
    while ((m = entryRe.exec(String(xmlText || ""))) !== null) {
      const block = m[1];
      const idM = /<id\b[^>]*>([\s\S]*?)<\/id>/i.exec(block);
      const entryId = idM ? idM[1].trim().replace(/^t3_/, "") : "";
      const linkM = /<link\b[^>]*href=["']([^"']+)["']/i.exec(block);
      const postUrl = linkM ? decodeHtmlEntities(linkM[1].trim()) : "";
      if (!entryId || !postUrl) continue;

      const titleM = /<title\b[^>]*>([\s\S]*?)<\/title>/i.exec(block);
      const title = titleM ? decodeHtmlEntities(titleM[1].trim()) : "";

      const authorM = /<author\b[^>]*>[\s\S]*?<name\b[^>]*>([\s\S]*?)<\/name>/i.exec(block);
      const authorRaw = authorM
        ? decodeHtmlEntities(authorM[1].trim()).replace(/^\/+/, "")
        : "unknown";

      const catM = /<category\b[^>]*term=["']([^"']+)["']/i.exec(block);
      const sub = catM ? decodeHtmlEntities(catM[1].trim()) : "";

      const contentM = /<content\b[^>]*>([\s\S]*?)<\/content>/i.exec(block);
      const rawContent = contentM ? decodeHtmlEntities(contentM[1]) : "";
      const candidateUrls = [];
      let hm;
      HREF_RE.lastIndex = 0;
      while ((hm = HREF_RE.exec(rawContent)) !== null) {
        if (!hm[1].includes("reddit.com")) candidateUrls.push(hm[1]);
      }
      const cleanBody = rawContent
        .replace(/<[^>]+>/g, " ")
        .replace(/\s+/g, " ")
        .trim();
      const combinedText = cleanBody ? `${title}\n${cleanBody}`.trim() : title;

      const updatedM = /<updated\b[^>]*>([\s\S]*?)<\/updated>/i.exec(block);
      const createdAt = updatedM ? parseSocialTimestamp(updatedM[1].trim()) : null;

      posts.push({
        platform: Platform.REDDIT,
        postId: entryId,
        postUrl,
        author: authorRaw.startsWith("u/") ? authorRaw : `u/${authorRaw}`,
        text: combinedText,
        candidateUrls,
        sourceContext: sub ? `r/${sub}` : "",
        createdAt,
      });
    }
    return posts;
  }

  async _getOauthHeaders() {
    const cid = this.settings.redditClientId;
    const secret = this.settings.redditClientSecret;
    if (!cid || !secret) return null;

    const now = Date.now();
    if (this._oauthToken && now < this._oauthExpiresAtMs - 60_000) {
      return { Authorization: `Bearer ${this._oauthToken}` };
    }

    const basic = Buffer.from(`${cid}:${secret}`).toString("base64");
    const resp = await fetch("https://www.reddit.com/api/v1/access_token", {
      method: "POST",
      signal: AbortSignal.timeout(this.settings.requestTimeoutSeconds * 1000),
      headers: {
        Authorization: `Basic ${basic}`,
        "User-Agent": this.settings.redditUserAgent,
        "Content-Type": "application/x-www-form-urlencoded",
      },
      body: new URLSearchParams({ grant_type: "client_credentials" }),
    });
    if (!resp.ok) throw new Error(`Reddit OAuth HTTP ${resp.status}`);
    const payload = await resp.json();
    this._oauthToken = payload.access_token;
    this._oauthExpiresAtMs = now + Number(payload.expires_in || 3600) * 1000;
    return { Authorization: `Bearer ${this._oauthToken}` };
  }

  async _fetchListingJson(pathStr, params) {
    const oauthHeaders = await this._getOauthHeaders();
    const baseUrl = oauthHeaders ? "https://oauth.reddit.com" : "https://www.reddit.com";
    const url = new URL(`${baseUrl}${pathStr}`);
    for (const [k, v] of Object.entries(params || {})) {
      url.searchParams.set(k, String(v));
    }

    let resp;
    try {
      resp = await fetch(url, {
        signal: AbortSignal.timeout(this.settings.requestTimeoutSeconds * 1000),
        headers: {
          "User-Agent": this.settings.redditUserAgent,
          Accept: "application/json, application/atom+xml, text/xml;q=0.9, */*;q=0.8",
          "Accept-Language": "en-US,en;q=0.9",
          ...(oauthHeaders || {}),
        },
      });
    } catch (err) {
      this._jsonBlockedUntilMs = Date.now() + 300_000;
      console.warn(
        `[Reddit] JSON tidak dapat dijangkau (${err?.message || err}); beralih ke fallback RSS/Mirror.`
      );
      return null;
    }

    if (resp.status === 429) {
      const retry = Number.parseInt(resp.headers.get("retry-after") || "60", 10) || 60;
      this._cooldownUntilMs = Date.now() + retry * 1000;
      console.warn(`[Reddit] Rate limited (429). Cooldown ${retry}s.`);
      return [];
    }
    if (resp.status === 403) {
      this._jsonBlockedUntilMs = Date.now() + 600_000;
      console.warn("[Reddit] JSON diblokir (HTTP 403); beralih ke fallback RSS/Mirror.");
      return null;
    }
    if (!resp.ok) throw new Error(`Reddit HTTP ${resp.status}`);
    this._activeMode = oauthHeaders ? "Reddit OAuth API" : "Reddit Public JSON";
    return RedditScraper.parseListingPayload(await resp.json());
  }

  async _fetchRss(pathStr, params) {
    if (Date.now() < this._rssBlockedUntilMs) return null;
    const url = new URL(`https://www.reddit.com${pathStr}`);
    for (const [k, v] of Object.entries(params || {})) {
      url.searchParams.set(k, String(v));
    }
    let resp;
    try {
      resp = await fetch(url, {
        signal: AbortSignal.timeout(this.settings.requestTimeoutSeconds * 1000),
        headers: {
          "User-Agent": this.settings.redditUserAgent,
          Accept: "application/atom+xml, text/xml;q=0.9, */*;q=0.8",
        },
      });
    } catch {
      this._rssBlockedUntilMs = Date.now() + 300_000;
      return null;
    }

    if ([403, 429].includes(resp.status)) {
      this._rssBlockedUntilMs = Date.now() + 600_000;
      return null;
    }
    if (resp.status === 404) return null;
    if (!resp.ok) throw new Error(`Reddit RSS HTTP ${resp.status}`);
    this._activeMode = "Reddit Atom RSS";
    return RedditScraper.parseRedditRssXml(await resp.text());
  }

  async _fetchMirrors(queries) {
    const now = Date.now();
    if (now < this._mirrorCooldownUntilMs || !queries || queries.length === 0) {
      return [];
    }
    const query = queries[this._queryCursor % queries.length];
    const cleanQ = query.replace(/^https?:\/\//i, "").replace(/\/+$/, "");

    const endpoints = [
      [
        "Arctic Shift",
        "https://arctic-shift.photon-reddit.com/api/posts/search",
        { query: cleanQ, limit: "25", sort: "desc" },
      ],
      [
        "PullPush",
        "https://api.pullpush.io/reddit/search/submission/",
        { q: cleanQ, size: "25", sort: "desc" },
      ],
    ];

    for (const [label, baseUrl, params] of endpoints) {
      if (now < (this._disabledMirrors.get(label) || 0)) continue;
      try {
        const u = new URL(baseUrl);
        for (const [k, v] of Object.entries(params)) u.searchParams.set(k, v);
        const resp = await fetch(u, {
          redirect: "manual",
          signal: AbortSignal.timeout(4000),
          headers: { "User-Agent": this.settings.redditUserAgent },
        });
        if (resp.status >= 300 && resp.status < 400) {
          this._disabledMirrors.set(label, now + 1_800_000);
          continue;
        }
        if (resp.status === 200) {
          const parsed = RedditScraper.parseMirrorSubmissions(await resp.json());
          this._activeMode = `Reddit Mirror (${label})`;
          if (parsed.length > 0) return parsed;
        } else if ([403, 404, 429, 503].includes(resp.status)) {
          this._disabledMirrors.set(label, now + 600_000);
        }
      } catch {
        this._disabledMirrors.set(label, now + 600_000);
      }
    }

    try {
      const qExpr = cleanQ.includes("/") ? cleanQ : `"${cleanQ}"`;
      const u = new URL("https://www.bing.com/search");
      u.searchParams.set("q", `site:reddit.com ${qExpr}`);
      u.searchParams.set("format", "rss");
      u.searchParams.set("count", "20");
      const bingResp = await fetch(u, {
        signal: AbortSignal.timeout(this.settings.requestTimeoutSeconds * 1000),
        headers: {
          "User-Agent":
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/134.0.0.0 Safari/537.36",
          Accept: "application/rss+xml, application/xml, text/xml",
        },
      });
      if (bingResp.ok) {
        const xml = await bingResp.text();
        if (xml.slice(0, 500).toLowerCase().includes("<rss")) {
          const posts = [];
          const itemRe = /<item\b[^>]*>([\s\S]*?)<\/item>/gi;
          let m;
          while ((m = itemRe.exec(xml)) !== null) {
            const block = m[1];
            const linkM = /<link\b[^>]*>([\s\S]*?)<\/link>/i.exec(block);
            const titleM = /<title\b[^>]*>([\s\S]*?)<\/title>/i.exec(block);
            const descM = /<description\b[^>]*>([\s\S]*?)<\/description>/i.exec(block);
            const pubM = /<pubDate\b[^>]*>([\s\S]*?)<\/pubDate>/i.exec(block);
            const link = unwrapBingUrl(linkM ? decodeHtmlEntities(linkM[1].trim()) : "");
            if (!link.includes("reddit.com/")) continue;
            const pid = link.replace(/\/+$/, "").split("/").pop() || link;
            const title = titleM ? decodeHtmlEntities(titleM[1].trim()) : "";
            const desc = descM ? decodeHtmlEntities(descM[1].trim()) : "";
            posts.push({
              platform: Platform.REDDIT,
              postId: pid,
              postUrl: link,
              author: "u/reddit",
              text: `${title}\n${desc}`.trim(),
              candidateUrls: [],
              sourceContext: "bing-index",
              createdAt: pubM ? parseSocialTimestamp(pubM[1].trim()) : null,
            });
          }
          this._activeMode = "Reddit via Bing RSS";
          return posts;
        }
      }
    } catch {
      // ignore
    }

    this._mirrorCooldownUntilMs = now + 120_000;
    return [];
  }

  async _fetchViaPlaywrightOldReddit(queries) {
    if (!queries || queries.length === 0 || this._playwrightUnavailable) return [];
    try {
      if (!this._context) {
        this._browser = await launchPlaywrightBrowser(this.settings);
        this._context = await this._browser.newContext({
          viewport: { width: 1280, height: 900 },
        });
      }
    } catch {
      this._playwrightUnavailable = true;
      return [];
    }

    const query = queries[this._queryCursor % queries.length];
    const cleanQ = query.replace(/^https?:\/\//i, "").replace(/\/+$/, "");
    const page = await this._context.newPage();
    try {
      const searchUrl = `https://old.reddit.com/search?q=${encodeURIComponent(
        cleanQ
      )}&sort=new&t=day`;
      await page.goto(searchUrl, { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(1500);
      const items = await page.$$eval(".search-result-link", (els) =>
        els.slice(0, 20).map((el) => {
          const titleEl = el.querySelector("a.search-title");
          const commentsEl = el.querySelector("a.search-comments");
          const authorEl = el.querySelector("a.author");
          const subEl = el.querySelector("a.search-subreddit-link");
          const timeEl = el.querySelector("time");
          const bodyEl = el.querySelector(".search-result-body");
          const links = Array.from(el.querySelectorAll("a[href]")).map((a) => a.href);
          return {
            title: titleEl ? titleEl.innerText : "",
            titleHref: titleEl ? titleEl.href : "",
            commentsHref: commentsEl ? commentsEl.href : "",
            author: authorEl ? authorEl.innerText : "unknown",
            sub: subEl ? subEl.innerText : "",
            datetime: timeEl ? timeEl.getAttribute("datetime") : "",
            body: bodyEl ? bodyEl.innerText : "",
            links,
          };
        })
      );
      const posts = [];
      for (const item of items) {
        const postUrl = String(item.commentsHref || item.titleHref || "").split("?")[0];
        if (!postUrl.includes("reddit.com")) continue;
        const postId = postUrl.replace(/\/+$/, "").split("/").pop();
        if (!postId) continue;
        const candUrls = (item.links || []).filter((u) => !String(u).includes("reddit.com"));
        if (item.titleHref && !String(item.titleHref).includes("reddit.com")) {
          candUrls.push(String(item.titleHref));
        }
        const sub = String(item.sub || "").trim();
        const author = String(item.author || "unknown").trim();
        posts.push({
          platform: Platform.REDDIT,
          postId,
          postUrl,
          author: author.startsWith("u/") ? author : `u/${author}`,
          text: `${item.title || ""}\n${item.body || ""}`.trim(),
          candidateUrls: candUrls,
          sourceContext: sub.startsWith("r/") ? sub : sub ? `r/${sub}` : "",
          createdAt: item.datetime ? parseSocialTimestamp(item.datetime) : null,
        });
      }
      if (posts.length > 0) this._activeMode = "Reddit Playwright (old.reddit.com)";
      return posts;
    } catch {
      return [];
    } finally {
      await page.close();
    }
  }

  async fetchRecentPosts() {
    if (!this.settings.redditEnabled) return [];
    const now = Date.now();
    if (now < this._cooldownUntilMs) return [];

    if (
      this.settings.fastMode &&
      this.settings.pollIntervalSeconds < 20 &&
      this._lastFetchMs > 0 &&
      now - this._lastFetchMs <
        Math.max(30, this.settings.secondaryScanIntervalSeconds) * 1000
    ) {
      return [];
    }
    this._lastFetchMs = now;

    const collected = new Map();
    const queries = this.settings.searchQueries || [];
    let useJson =
      now >= this._jsonBlockedUntilMs ||
      Boolean(this.settings.redditClientId && this.settings.redditClientSecret);

    if (useJson) {
      if (this.settings.redditSubreddits.length > 0) {
        const joined = this.settings.redditSubreddits.join("+");
        const subPosts = await this._fetchListingJson(`/r/${joined}/new.json`, {
          limit: 25,
          raw_json: 1,
        });
        if (subPosts === null) {
          useJson = false;
        } else {
          for (const p of subPosts) collected.set(p.postId, p);
        }
      }
      if (useJson && queries.length > 0) {
        const batch = this.settings.redditClientId
          ? queries.length
          : Math.min(2, queries.length);
        for (let i = 0; i < batch; i += 1) {
          const query = queries[this._queryCursor % queries.length];
          this._queryCursor = (this._queryCursor + 1) % queries.length;
          const cleanQ = query.replace(/^https?:\/\//i, "").replace(/\/+$/, "");
          const qPosts = await this._fetchListingJson("/search.json", {
            q: cleanQ.includes("/") ? `"${cleanQ}"` : cleanQ,
            sort: "new",
            t: "day",
            limit: 25,
            raw_json: 1,
          });
          if (qPosts === null) {
            useJson = false;
            break;
          }
          for (const p of qPosts) collected.set(p.postId, p);
        }
      }
    }

    let rssSearchOk = false;
    if (!useJson && now >= this._rssBlockedUntilMs) {
      if (this.settings.redditSubreddits.length > 0 && !this._subRssUnsupported) {
        const joined = this.settings.redditSubreddits.join("+");
        const rPosts = await this._fetchRss(`/r/${joined}/new.rss`, { limit: 25 });
        if (rPosts === null) {
          this._subRssUnsupported = true;
          for (const sub of this.settings.redditSubreddits.slice(0, 2)) {
            const ind = await this._fetchRss(`/r/${sub}/new.rss`, { limit: 15 });
            if (ind) for (const p of ind) collected.set(p.postId, p);
          }
        } else {
          for (const p of rPosts) collected.set(p.postId, p);
        }
      }
      if (queries.length > 0 && now >= this._rssBlockedUntilMs) {
        const query = queries[this._queryCursor % queries.length];
        const cleanQ = query.replace(/^https?:\/\//i, "").replace(/\/+$/, "");
        const qRss = await this._fetchRss("/search.rss", {
          q: cleanQ.includes("/") ? `"${cleanQ}"` : cleanQ,
          sort: "new",
        });
        if (qRss !== null) {
          rssSearchOk = true;
          this._queryCursor = (this._queryCursor + 1) % queries.length;
          for (const p of qRss) collected.set(p.postId, p);
        }
      }
    }

    if (!useJson && !rssSearchOk) {
      const mirrorPosts = await this._fetchMirrors(queries);
      for (const p of mirrorPosts) collected.set(p.postId, p);

      if (collected.size === 0 && !this._playwrightUnavailable) {
        const pwPosts = await this._fetchViaPlaywrightOldReddit(queries);
        for (const p of pwPosts) collected.set(p.postId, p);
      }
      if (queries.length > 0) {
        this._queryCursor = (this._queryCursor + 1) % queries.length;
      }
    }

    const posts = [...collected.values()];
    if (this.settings.resolveShortUrls && posts.length > 0) {
      await resolvePostShortUrls(posts);
    }
    return posts;
  }

  async close() {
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
