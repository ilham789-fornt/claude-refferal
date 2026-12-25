import { parseSocialTimestamp } from "../extractor.js";
import { Platform } from "../models.js";
import { resolvePostShortUrls } from "./base.js";

const SECONDARY_CUES = ["referral", "refferal", "invite", "guest pass", "pass", "redeem", "code"];

export class BlueskyScraper {
  /**
   * Real-time Bluesky monitor:
   * - Primary: public Jetstream WebSocket firehose (0 auth, <1s latency, no Chrome).
   * - Optional: authenticated app.bsky.feed.searchPosts if BSKY_IDENTIFIER & BSKY_APP_PASSWORD set.
   */
  constructor(settings, fetchImpl = globalThis.fetch) {
    this.settings = settings;
    this._fetch = fetchImpl;
    this.platform = Platform.BLUESKY;
    this._buffer = [];
    this._ws = null;
    this._wsStopped = false;
    this._reconnectTimer = null;
    this._backoffMs = 5_000;
    this._accessJwt = null;
    this._jwtFetchedAtMs = 0;
    this._lastApiSearchMs = 0;
    this._queryCursor = 0;
  }

  statusSummary() {
    if (!this.settings.blueskyEnabled) return [false, "Dinonaktifkan di .env"];
    if (this.settings.bskyIdentifier && this.settings.bskyAppPassword) {
      return [true, "Aktif (Jetstream Real-Time + Bluesky Search API)"];
    }
    return [true, "Aktif (Jetstream WebSocket Real-Time)"];
  }

  static parseJetstreamEvent(event) {
    if (!event || event.kind !== "commit") return null;
    const commit = event.commit;
    if (!commit || commit.operation !== "create") return null;
    if (commit.collection && commit.collection !== "app.bsky.feed.post") return null;

    const record = commit.record || {};
    const text = String(record.text || "");
    const urls = [];

    for (const facet of record.facets || []) {
      for (const feat of facet.features || []) {
        if (feat?.uri) urls.push(String(feat.uri));
      }
    }
    if (record.embed?.external?.uri) {
      urls.push(String(record.embed.external.uri));
    }

    const haystack = `${text} ${urls.join(" ")}`.toLowerCase();
    const hasClaude = haystack.includes("claude.ai") || haystack.includes("claude");
    if (!hasClaude) return null;

    // Require URL token or referral cue so casual "claude" mentions aren't buffered unnecessarily
    const hasRelevantCue =
      haystack.includes("claude.ai/") ||
      haystack.includes("anthropic.com/") ||
      SECONDARY_CUES.some((k) => haystack.includes(k));
    if (!hasRelevantCue) return null;

    const did = String(event.did || "").trim();
    const rkey = String(commit.rkey || "").trim();
    if (!did || !rkey) return null;

    return {
      platform: Platform.BLUESKY,
      postId: `${did}:${rkey}`,
      postUrl: `https://bsky.app/profile/${did}/post/${rkey}`,
      author: did,
      text,
      candidateUrls: urls,
      sourceContext: "jetstream",
      createdAt: record.createdAt ? parseSocialTimestamp(record.createdAt) || new Date() : new Date(),
    };
  }

  static parseSearchPosts(payload) {
    const posts = [];
    for (const item of payload?.posts || []) {
      const uri = String(item?.uri || "").trim();
      const authorHandle = item?.author?.handle || item?.author?.did || "unknown";
      const rkey = uri.split("/").pop();
      if (!rkey) continue;

      const record = item?.record || {};
      const urls = [];
      for (const facet of record.facets || []) {
        for (const feat of facet.features || []) {
          if (feat?.uri) urls.push(String(feat.uri));
        }
      }
      if (item?.embed?.external?.uri) {
        urls.push(String(item.embed.external.uri));
      }

      posts.push({
        platform: Platform.BLUESKY,
        postId: uri,
        postUrl: `https://bsky.app/profile/${authorHandle}/post/${rkey}`,
        author: `@${String(authorHandle).replace(/^@/, "")}`,
        text: String(record.text || ""),
        candidateUrls: urls,
        sourceContext: "bsky-search",
        createdAt: record.createdAt ? parseSocialTimestamp(record.createdAt) : null,
      });
    }
    return posts;
  }

  async _ensureJetstream() {
    if (this._wsStopped || this._ws || !this.settings.blueskyJetstreamUrl) return;
    let WsCtor = globalThis.WebSocket;
    if (!WsCtor) {
      try {
        const mod = await import("ws");
        WsCtor = mod.WebSocket || mod.default;
      } catch {
        return;
      }
    }
    if (!WsCtor) return;

    try {
      const ws = new WsCtor(this.settings.blueskyJetstreamUrl);
      this._ws = ws;

      const onMessage = (rawData) => {
        try {
          const text =
            typeof rawData === "string"
              ? rawData
              : Buffer.isBuffer(rawData)
                ? rawData.toString("utf8")
                : String(rawData?.data ?? rawData ?? "");
          if (!text.toLowerCase().includes("claude")) return;
          const event = JSON.parse(text);
          const post = BlueskyScraper.parseJetstreamEvent(event);
          if (post) {
            this._buffer.push(post);
            if (this._buffer.length > 100) {
              this._buffer.shift();
            }
          }
        } catch {
          // ignore malformed frames
        }
      };

      const scheduleReconnect = () => {
        this._ws = null;
        if (this._wsStopped) return;
        const delay = this._backoffMs;
        this._backoffMs = Math.min(30_000, this._backoffMs * 2);
        this._reconnectTimer = setTimeout(() => {
          this._reconnectTimer = null;
          this._ensureJetstream().catch(() => {});
        }, delay);
        if (typeof this._reconnectTimer.unref === "function") {
          this._reconnectTimer.unref();
        }
      };

      if (typeof ws.on === "function") {
        ws.on("open", () => {
          this._backoffMs = 5_000;
        });
        ws.on("message", onMessage);
        ws.on("error", () => {});
        ws.on("close", scheduleReconnect);
      } else {
        ws.onopen = () => {
          this._backoffMs = 5_000;
        };
        ws.onmessage = onMessage;
        ws.onerror = () => {};
        ws.onclose = scheduleReconnect;
      }
    } catch {
      this._ws = null;
    }
  }

  async _ensureAccessJwt() {
    if (!this.settings.bskyIdentifier || !this.settings.bskyAppPassword) return null;
    if (this._accessJwt && Date.now() - this._jwtFetchedAtMs < 3_000_000) {
      return this._accessJwt;
    }
    const resp = await this._fetch(
      "https://bsky.social/xrpc/com.atproto.server.createSession",
      {
        method: "POST",
        signal: AbortSignal.timeout((this.settings.requestTimeoutSeconds || 15) * 1000),
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          identifier: this.settings.bskyIdentifier,
          password: this.settings.bskyAppPassword,
        }),
      }
    );
    if (!resp.ok) return null;
    const data = await resp.json();
    if (data?.accessJwt) {
      this._accessJwt = data.accessJwt;
      this._jwtFetchedAtMs = Date.now();
      return this._accessJwt;
    }
    return null;
  }

  async _fetchViaSearchApi() {
    const token = await this._ensureAccessJwt();
    if (!token) return [];
    const queries = this.settings.searchQueries || ["claude.ai/referral"];
    const q = queries[this._queryCursor % queries.length];
    this._queryCursor = (this._queryCursor + 1) % queries.length;

    const u = new URL("https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts");
    u.searchParams.set("q", q);
    u.searchParams.set("sort", "latest");
    u.searchParams.set("limit", "25");

    const resp = await this._fetch(u, {
      signal: AbortSignal.timeout((this.settings.requestTimeoutSeconds || 15) * 1000),
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!resp.ok) return [];
    const payload = await resp.json();
    return BlueskyScraper.parseSearchPosts(payload);
  }

  async fetchRecentPosts() {
    if (!this.settings.blueskyEnabled) return [];
    this._wsStopped = false;
    await this._ensureJetstream();

    const collected = new Map();
    if (this._buffer.length > 0) {
      const drained = this._buffer.splice(0, this._buffer.length);
      for (const p of drained) collected.set(p.postId, p);
    }

    const now = Date.now();
    const searchCooldownMs =
      Math.max(20, this.settings.secondaryScanIntervalSeconds || 45) * 1000;
    if (
      this.settings.bskyIdentifier &&
      this.settings.bskyAppPassword &&
      now - this._lastApiSearchMs >= searchCooldownMs
    ) {
      this._lastApiSearchMs = now;
      try {
        for (const p of await this._fetchViaSearchApi()) {
          collected.set(p.postId, p);
        }
      } catch {
        // non-fatal when Jetstream is active
      }
    }

    const posts = [...collected.values()];
    if (this.settings.resolveShortUrls && posts.length > 0) {
      await resolvePostShortUrls(posts);
    }
    return posts;
  }

  async close() {
    this._wsStopped = true;
    if (this._reconnectTimer) {
      clearTimeout(this._reconnectTimer);
      this._reconnectTimer = null;
    }
    if (this._ws) {
      try {
        if (typeof this._ws.terminate === "function") this._ws.terminate();
        else this._ws.close();
      } catch {
        // ignore
      }
      this._ws = null;
    }
  }
}
