import { extractMatchesFromPost, isClaudeReferralUrl, normalizeReferralUrl } from "./extractor.js";
import { Platform } from "./models.js";

const AI_CUE_KEYWORDS = [
  "referral",
  "refferal",
  "referal",
  "reff",
  "invite",
  "guest pass",
  "free pass",
  "pass",
  "gratis",
  "free pro",
  "7 day",
  "7 days",
  "7 hari",
  "kode",
  "code",
  "redeem",
  "claim",
  "[.]",
  "(dot)",
  "dot ai",
];

function stripCodeFences(raw) {
  return String(raw || "")
    .replace(/^```(?:json)?\s*/i, "")
    .replace(/\s*```$/i, "")
    .trim();
}

export class GeminiAgent {
  /**
   * Low-cost Gemini Flash-Lite agent for:
   * 1) Smart extraction of obfuscated / split referral codes when regex misses.
   * 2) Periodic broad web discovery via Gemini Google Search Grounding (throttled & capped).
   */
  constructor(settings, fetchImpl = globalThis.fetch) {
    this.settings = settings;
    this._fetch = fetchImpl;
    this._dayKey = "";
    this._extractCallsToday = 0;
    this._searchCallsToday = 0;
    this._lastWebDiscoveryMs = 0;
    this._cooldownUntilMs = 0;
  }

  _rollDayIfNeeded() {
    const today = new Date().toISOString().slice(0, 10);
    if (this._dayKey !== today) {
      this._dayKey = today;
      this._extractCallsToday = 0;
      this._searchCallsToday = 0;
    }
  }

  isConfigured() {
    return Boolean(this.settings.geminiApiKey);
  }

  extractorStatusSummary() {
    if (!this.settings.geminiApiKey) {
      return [false, "Nonaktif (isi GEMINI_API_KEY dari aistudio.google.com)"];
    }
    if (!this.settings.geminiAiExtractor) {
      return [false, "Dinonaktifkan di .env (GEMINI_AI_EXTRACTOR=false)"];
    }
    this._rollDayIfNeeded();
    return [
      true,
      `Aktif (${this.settings.geminiModel} | ${this._extractCallsToday}/${this.settings.geminiMaxDailyCalls} hari ini)`,
    ];
  }

  discoveryStatusSummary() {
    if (!this.settings.geminiApiKey) {
      return [false, "Nonaktif (isi GEMINI_API_KEY)"];
    }
    if (!this.settings.geminiWebDiscovery) {
      return [false, "Dinonaktifkan di .env (GEMINI_WEB_DISCOVERY=false)"];
    }
    this._rollDayIfNeeded();
    return [
      true,
      `Aktif (${this.settings.geminiModel} + Google Search tiap ${this.settings.geminiWebSearchIntervalSeconds}s | ${this._searchCallsToday}/${this.settings.geminiMaxDailySearches} hari ini)`,
    ];
  }

  static isPromisingForAi(post) {
    const text = String(post?.text || "");
    if (text.trim().length < 15) return false;
    const low = text.toLowerCase();
    if (!low.includes("claude") && !low.includes("anthropic")) return false;
    return AI_CUE_KEYWORDS.some((kw) => low.includes(kw));
  }

  async _callGenerateContent(body) {
    if (!this.settings.geminiApiKey) return null;
    if (Date.now() < this._cooldownUntilMs) return null;

    const model = encodeURIComponent(this.settings.geminiModel || "gemini-2.5-flash-lite");
    const url = `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent?key=${encodeURIComponent(
      this.settings.geminiApiKey
    )}`;

    const resp = await this._fetch(url, {
      method: "POST",
      signal: AbortSignal.timeout(Math.max(10_000, (this.settings.requestTimeoutSeconds || 15) * 1000)),
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if ([429, 503].includes(resp.status)) {
      this._cooldownUntilMs = Date.now() + 120_000;
      throw new Error(`Gemini rate-limit/unavailable (HTTP ${resp.status})`);
    }
    if (!resp.ok) {
      const errText = await resp.text().catch(() => "");
      throw new Error(`Gemini HTTP ${resp.status}: ${errText.slice(0, 120)}`);
    }
    return resp.json();
  }

  async extractMatchesFromPost(post, strictUrlOnly = false, extraPatterns = []) {
    if (!this.settings.geminiApiKey || !this.settings.geminiAiExtractor) return [];
    if (!GeminiAgent.isPromisingForAi(post)) return [];

    this._rollDayIfNeeded();
    if (this._extractCallsToday >= (this.settings.geminiMaxDailyCalls || 300)) {
      return [];
    }
    this._extractCallsToday += 1;

    const urlsHint = (post.candidateUrls || []).slice(0, 6).join(", ");
    const prompt = [
      "You extract genuine Claude referral or invite links shared in social media posts.",
      "Rules:",
      "- Only return full Claude referral/invite URLs directly present, obfuscated (e.g. claude[.]ai/referral/CODE), or explicitly split inside the post.",
      "- NEVER invent, guess, or complete a code that is not present.",
      "- If the post is only asking for a link or discussing Claude without sharing a specific referral code/URL, return empty array.",
      '- Output strict JSON only: {"referral_urls": ["https://claude.ai/referral/..."]}',
      "",
      `Post Author: ${post.author || "unknown"}`,
      `Post Text:\n${String(post.text || "").slice(0, 900)}`,
      urlsHint ? `Attached URLs: ${urlsHint}` : "",
    ]
      .filter(Boolean)
      .join("\n");

    let payload;
    try {
      payload = await this._callGenerateContent({
        contents: [{ parts: [{ text: prompt }] }],
        generationConfig: {
          temperature: 0,
          maxOutputTokens: 256,
          responseMimeType: "application/json",
        },
      });
    } catch (err) {
      console.warn(`[gemini] AI extractor skipped: ${err?.message || err}`);
      return [];
    }

    const rawText = payload?.candidates?.[0]?.content?.parts?.[0]?.text || "";
    if (!rawText) return [];

    let urls = [];
    try {
      const parsed = JSON.parse(stripCodeFences(rawText));
      if (Array.isArray(parsed?.referral_urls)) {
        urls = parsed.referral_urls.map(String);
      }
    } catch {
      return [];
    }

    const validUrls = [];
    for (const u of urls) {
      const norm = normalizeReferralUrl(u);
      if (norm && isClaudeReferralUrl(norm, post.text, strictUrlOnly, extraPatterns)) {
        validUrls.push(norm);
      }
    }
    if (validUrls.length === 0) return [];

    const augmentedPost = {
      ...post,
      candidateUrls: [...(post.candidateUrls || []), ...validUrls],
    };
    return extractMatchesFromPost(augmentedPost, strictUrlOnly, extraPatterns);
  }

  async discoverWebPosts() {
    if (!this.settings.geminiApiKey || !this.settings.geminiWebDiscovery) return [];

    const now = Date.now();
    const intervalMs = (this.settings.geminiWebSearchIntervalSeconds || 300) * 1000;
    if (this._lastWebDiscoveryMs > 0 && now - this._lastWebDiscoveryMs < intervalMs) {
      return [];
    }

    this._rollDayIfNeeded();
    if (this._searchCallsToday >= (this.settings.geminiMaxDailySearches || 40)) {
      return [];
    }

    this._lastWebDiscoveryMs = now;
    this._searchCallsToday += 1;

    const queryList = (this.settings.searchQueries || ["claude.ai/referral"])
      .slice(0, 3)
      .join(", ");
    const prompt = [
      `Search the public web right now for very recent posts, blogs, pastebins, forums, or GitHub/Reddit/social pages sharing active Claude referral or guest pass links matching: ${queryList}.`,
      "Return up to 10 findings as a JSON array of objects with fields: post_url, referral_url, author, snippet.",
      "Only include real URLs actually observed in search results; never invent referral codes.",
    ].join("\n");

    const payload = await this._callGenerateContent({
      contents: [{ parts: [{ text: prompt }] }],
      tools: [{ google_search: {} }],
      generationConfig: {
        temperature: 0,
        maxOutputTokens: 700,
      },
    });
    if (!payload) return [];

    return GeminiAgent.parseDiscoveryResponse(payload);
  }

  static parseDiscoveryResponse(payload) {
    const candidate = payload?.candidates?.[0] || {};
    const partsText = (candidate?.content?.parts || [])
      .map((p) => p?.text || "")
      .join("\n")
      .trim();

    const posts = [];
    const seen = new Set();

    // 1) Try parsing structured JSON array from response text
    const jsonMatch = /\[[\s\S]*\]/.exec(stripCodeFences(partsText));
    if (jsonMatch) {
      try {
        const items = JSON.parse(jsonMatch[0]);
        if (Array.isArray(items)) {
          for (const item of items) {
            const refUrl = String(item?.referral_url || "").trim();
            const postUrl = String(item?.post_url || refUrl).trim();
            if (!postUrl || seen.has(postUrl)) continue;
            seen.add(postUrl);
            posts.push({
              platform: Platform.WEB,
              postId: postUrl.slice(-48),
              postUrl,
              author: String(item?.author || "web-discovery").trim(),
              text: `${item?.snippet || ""}\n${refUrl}`.trim(),
              candidateUrls: refUrl ? [refUrl] : [],
              sourceContext: "gemini-search",
              createdAt: new Date(),
            });
          }
        }
      } catch {
        // Fallback to grounding chunks below
      }
    }

    // 2) Also harvest groundingMetadata chunks + raw text URLs
    const chunks = candidate?.groundingMetadata?.groundingChunks || [];
    for (const chunk of chunks) {
      const uri = String(chunk?.web?.uri || "").trim();
      const title = String(chunk?.web?.title || "").trim();
      if (!uri || seen.has(uri)) continue;
      seen.add(uri);
      posts.push({
        platform: Platform.WEB,
        postId: uri.slice(-48),
        postUrl: uri,
        author: title || "gemini-grounding",
        text: `${title}\n${partsText}`.slice(0, 600),
        candidateUrls: [uri],
        sourceContext: "gemini-search",
        createdAt: new Date(),
      });
    }

    return posts;
  }
}

export class GeminiWebDiscoveryScraper {
  constructor(agent) {
    this.agent = agent;
    this.platform = Platform.WEB;
  }

  statusSummary() {
    return this.agent.discoveryStatusSummary();
  }

  async fetchRecentPosts() {
    return this.agent.discoverWebPosts();
  }

  async close() {}
}
