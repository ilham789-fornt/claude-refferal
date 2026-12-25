import { parseSocialTimestamp } from "../extractor.js";
import { Platform } from "../models.js";
import { decodeHtmlEntities, resolvePostShortUrls } from "./base.js";

const HREF_RE = /href=["']([^"']+)["']/gi;
const TAGS = ["claude", "anthropic", "claudeai"];

function parseMastodonContent(htmlStr) {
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

export class MastodonScraper {
  constructor(settings, fetchImpl = globalThis.fetch) {
    this.settings = settings;
    this._fetch = fetchImpl;
    this.platform = Platform.MASTODON;
    this._lastFetchMs = 0;
    this._cursor = 0;
    this._cooldownByInstance = new Map();
  }

  statusSummary() {
    if (!this.settings.mastodonEnabled) return [false, "Dinonaktifkan di .env"];
    return [true, "Aktif (Mastodon Fediverse Public Tag API)"];
  }

  static parseStatuses(items, instance = "mastodon.social") {
    const posts = [];
    for (const item of items || []) {
      const id = String(item?.id || "").trim();
      const postUrl = String(item?.url || item?.uri || "").trim();
      if (!id || !postUrl) continue;
      const { text, links } = parseMastodonContent(item?.content || "");
      const acct = String(item?.account?.acct || item?.account?.username || "unknown");
      posts.push({
        platform: Platform.MASTODON,
        postId: `${instance}:${id}`,
        postUrl,
        author: `@${acct.replace(/^@/, "")}`,
        text,
        candidateUrls: links,
        sourceContext: instance,
        createdAt: item?.created_at ? parseSocialTimestamp(item.created_at) : null,
      });
    }
    return posts;
  }

  async fetchRecentPosts() {
    if (!this.settings.mastodonEnabled) return [];
    const now = Date.now();
    const minIntervalMs =
      Math.max(20, this.settings.secondaryScanIntervalSeconds || 30) * 1000;
    if (this._lastFetchMs > 0 && now - this._lastFetchMs < minIntervalMs) {
      return [];
    }
    this._lastFetchMs = now;

    const instances = this.settings.mastodonInstances || ["mastodon.social"];
    const tag = TAGS[this._cursor % TAGS.length];
    const instance =
      instances[Math.floor(this._cursor / TAGS.length) % instances.length]
        .replace(/^https?:\/\//i, "")
        .replace(/\/+$/, "");
    this._cursor += 1;

    if ((this._cooldownByInstance.get(instance) || 0) > now) {
      return [];
    }

    const url = `https://${instance}/api/v1/timelines/tag/${encodeURIComponent(
      tag
    )}?limit=20`;
    const resp = await this._fetch(url, {
      signal: AbortSignal.timeout((this.settings.requestTimeoutSeconds || 15) * 1000),
      headers: { Accept: "application/json" },
    });
    if ([401, 403, 429, 503].includes(resp.status)) {
      this._cooldownByInstance.set(instance, now + 300_000);
      return [];
    }
    if (!resp.ok) throw new Error(`Mastodon ${instance} HTTP ${resp.status}`);
    const payload = await resp.json();
    const posts = MastodonScraper.parseStatuses(payload, instance);
    if (this.settings.resolveShortUrls && posts.length > 0) {
      await resolvePostShortUrls(posts);
    }
    return posts;
  }

  async close() {}
}
