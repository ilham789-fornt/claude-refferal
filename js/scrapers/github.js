import { parseSocialTimestamp } from "../extractor.js";
import { Platform } from "../models.js";
import { resolvePostShortUrls } from "./base.js";

export class GitHubScraper {
  constructor(settings, fetchImpl = globalThis.fetch) {
    this.settings = settings;
    this._fetch = fetchImpl;
    this.platform = Platform.GITHUB;
    this._lastFetchMs = 0;
    this._cooldownUntilMs = 0;
    this._queryCursor = 0;
  }

  statusSummary() {
    if (!this.settings.githubEnabled) return [false, "Dinonaktifkan di .env"];
    if (this.settings.githubToken) return [true, "Aktif (GitHub Search API + Token)"];
    return [true, "Aktif (GitHub Public Issues Search)"];
  }

  static parseIssues(payload) {
    const posts = [];
    for (const item of payload?.items || []) {
      const id = String(item?.id || "").trim();
      const postUrl = String(item?.html_url || "").trim();
      if (!id || !postUrl) continue;
      const title = String(item?.title || "").trim();
      const body = String(item?.body || "").trim();
      const login = String(item?.user?.login || "unknown");
      posts.push({
        platform: Platform.GITHUB,
        postId: id,
        postUrl,
        author: `@${login}`,
        text: [title, body].filter(Boolean).join("\n"),
        candidateUrls: [],
        sourceContext: "github-issue",
        createdAt: item?.created_at ? parseSocialTimestamp(item.created_at) : null,
      });
    }
    return posts;
  }

  async fetchRecentPosts() {
    if (!this.settings.githubEnabled) return [];
    const now = Date.now();
    if (now < this._cooldownUntilMs) return [];

    const minIntervalMs = this.settings.githubToken ? 20_000 : 45_000;
    if (this._lastFetchMs > 0 && now - this._lastFetchMs < minIntervalMs) {
      return [];
    }
    this._lastFetchMs = now;

    const queries = this.settings.searchQueries || ["claude.ai/referral"];
    const rawQ = String(queries[this._queryCursor % queries.length] || "claude.ai/referral");
    this._queryCursor = (this._queryCursor + 1) % queries.length;
    const cleanQ = rawQ.replace(/^https?:\/\//i, "").replace(/\/+$/, "");

    const u = new URL("https://api.github.com/search/issues");
    u.searchParams.set("q", `"${cleanQ}"`);
    u.searchParams.set("sort", "created");
    u.searchParams.set("order", "desc");
    u.searchParams.set("per_page", "15");

    const headers = {
      Accept: "application/vnd.github+json",
      "User-Agent": "ClaudeReferralMonitor/1.0",
    };
    if (this.settings.githubToken) {
      headers.Authorization = `Bearer ${this.settings.githubToken}`;
    }

    const resp = await this._fetch(u, {
      signal: AbortSignal.timeout((this.settings.requestTimeoutSeconds || 15) * 1000),
      headers,
    });
    if ([403, 429].includes(resp.status)) {
      this._cooldownUntilMs = now + 120_000;
      return [];
    }
    if (!resp.ok) throw new Error(`GitHub Search HTTP ${resp.status}`);
    const payload = await resp.json();
    const posts = GitHubScraper.parseIssues(payload);
    if (this.settings.resolveShortUrls && posts.length > 0) {
      await resolvePostShortUrls(posts);
    }
    return posts;
  }

  async close() {}
}
