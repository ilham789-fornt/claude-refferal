import { parseSocialTimestamp } from "../extractor.js";
import { Platform } from "../models.js";
import { decodeHtmlEntities, resolvePostShortUrls } from "./base.js";

const HREF_RE = /href=["']([^"']+)["']/gi;

function htmlToTextAndLinks(htmlStr) {
  const raw = String(htmlStr || "");
  const links = [];
  let m;
  while ((m = HREF_RE.exec(raw)) !== null) {
    links.push(decodeHtmlEntities(m[1]));
  }
  const text = decodeHtmlEntities(
    raw
      .replace(/<br\s*\/?>/gi, "\n")
      .replace(/<\/p>/gi, "\n")
      .replace(/<[^>]+>/g, " ")
      .replace(/[ \t]+/g, " ")
      .trim()
  );
  return { text, links };
}

export class HackerNewsScraper {
  constructor(settings, fetchImpl = globalThis.fetch) {
    this.settings = settings;
    this._fetch = fetchImpl;
    this.platform = Platform.HACKERNEWS;
    this._lastFetchMs = 0;
    this._queryCursor = 0;
  }

  statusSummary() {
    if (!this.settings.hackernewsEnabled) return [false, "Dinonaktifkan di .env"];
    return [true, "Aktif (HN Algolia Real-Time API)"];
  }

  static parseHits(payload) {
    const posts = [];
    for (const hit of payload?.hits || []) {
      const id = String(hit?.objectID || "").trim();
      if (!id) continue;
      const htmlBody = hit?.comment_text || hit?.story_text || "";
      const { text: bodyText, links } = htmlToTextAndLinks(htmlBody);
      const title = String(hit?.title || "").trim();
      const hitUrl = String(hit?.url || "").trim();
      if (hitUrl && !hitUrl.includes("news.ycombinator.com")) {
        links.unshift(hitUrl);
      }

      const combinedText = [title, bodyText, hitUrl].filter(Boolean).join("\n");
      const createdAt = hit?.created_at_i
        ? new Date(Number(hit.created_at_i) * 1000)
        : hit?.created_at
          ? parseSocialTimestamp(hit.created_at)
          : null;

      posts.push({
        platform: Platform.HACKERNEWS,
        postId: id,
        postUrl: `https://news.ycombinator.com/item?id=${id}`,
        author: hit?.author ? `hn/${hit.author}` : "hn/unknown",
        text: combinedText,
        candidateUrls: links,
        sourceContext: (hit?._tags || []).includes("comment") ? "comment" : "story",
        createdAt: createdAt && !Number.isNaN(createdAt.getTime()) ? createdAt : null,
      });
    }
    return posts;
  }

  async fetchRecentPosts() {
    if (!this.settings.hackernewsEnabled) return [];
    const now = Date.now();
    const minIntervalMs =
      Math.max(20, this.settings.secondaryScanIntervalSeconds || 30) * 1000;
    if (this._lastFetchMs > 0 && now - this._lastFetchMs < minIntervalMs) {
      return [];
    }
    this._lastFetchMs = now;

    const queries = this.settings.searchQueries || ["claude.ai/referral"];
    const rawQ = String(queries[this._queryCursor % queries.length] || "claude.ai/referral");
    this._queryCursor = (this._queryCursor + 1) % queries.length;
    const cleanQ = rawQ.replace(/^https?:\/\//i, "").replace(/\/+$/, "");

    const u = new URL("https://hn.algolia.com/api/v1/search_by_date");
    u.searchParams.set("query", cleanQ);
    u.searchParams.set("tags", "(story,comment)");
    u.searchParams.set("hitsPerPage", "20");

    const resp = await this._fetch(u, {
      signal: AbortSignal.timeout((this.settings.requestTimeoutSeconds || 15) * 1000),
      headers: { Accept: "application/json" },
    });
    if (!resp.ok) throw new Error(`HN Algolia HTTP ${resp.status}`);
    const payload = await resp.json();
    const posts = HackerNewsScraper.parseHits(payload);
    if (this.settings.resolveShortUrls && posts.length > 0) {
      await resolvePostShortUrls(posts);
    }
    return posts;
  }

  async close() {}
}
