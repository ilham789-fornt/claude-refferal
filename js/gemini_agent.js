import { extractMatchesFromPost, isClaudeReferralUrl, normalizeReferralUrl } from "./extractor.js";
import { Platform } from "./models.js";

const DEFAULT_GEMINI_MODEL = "gemini-2.5-flash-lite";
const DEFAULT_BOZROUTER_BASE_URL = "https://api.bozrouter.com/v1";
const DEFAULT_BOZROUTER_MODEL = "deepseek-v4.1-flash-1214";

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
   * AI agent for:
   * 1) Smart extraction of obfuscated / split referral codes when regex misses.
   * 2) Periodic throttled web discovery.
   *
   * Supports BozRouter (OpenAI-compatible gateway) and Gemini API.
   * BozRouter is used when BOZROUTER_API_KEY is set; Gemini is the fallback.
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

  _extractionProvider() {
    if (this.settings.bozrouterApiKey) return "bozrouter";
    if (this.settings.geminiApiKey) return "gemini";
    return null;
  }

  _discoveryProvider() {
    // Gemini is preferred for discovery because it supports Google Search grounding.
    if (this.settings.geminiApiKey) return "gemini";
    if (this.settings.bozrouterApiKey && this.settings.bozrouterWebDiscovery) {
      return "bozrouter";
    }
    return null;
  }

  _modelName(provider) {
    if (provider === "bozrouter") {
      return (this.settings.bozrouterModel || DEFAULT_BOZROUTER_MODEL).trim();
    }
    return (this.settings.geminiModel || DEFAULT_GEMINI_MODEL).trim();
  }

  _bozrouterBaseUrl() {
    return (
      this.settings.bozrouterBaseUrl || DEFAULT_BOZROUTER_BASE_URL
    )
      .trim()
      .replace(/\/+$/, "");
  }

  isConfigured() {
    return Boolean(this._extractionProvider() || this._discoveryProvider());
  }

  extractorStatusSummary() {
    const provider = this._extractionProvider();
    if (!provider) {
      return [false, "Nonaktif (isi BOZROUTER_API_KEY atau GEMINI_API_KEY di .env)"];
    }
    if (!this.settings.geminiAiExtractor) {
      return [false, "Dinonaktifkan di .env (GEMINI_AI_EXTRACTOR=false)"];
    }
    this._rollDayIfNeeded();
    const modelLabel =
      provider === "bozrouter"
        ? `BozRouter/${this._modelName(provider)}`
        : `Gemini/${this._modelName(provider)}`;
    return [
      true,
      `Aktif (${modelLabel} | ${this._extractCallsToday}/${this.settings.geminiMaxDailyCalls} hari ini)`,
    ];
  }

  discoveryStatusSummary() {
    if (!this.settings.geminiWebDiscovery) {
      return [false, "Dinonaktifkan di .env (GEMINI_WEB_DISCOVERY=false)"];
    }
    const provider = this._discoveryProvider();
    if (!provider) {
      if (this.settings.bozrouterApiKey && !this.settings.bozrouterWebDiscovery) {
        return [
          false,
          "Nonaktif (butuh GEMINI_API_KEY untuk Google Search; atau set BOZROUTER_WEB_DISCOVERY=true untuk mode tanpa live search)",
        ];
      }
      return [
        false,
        "Nonaktif (isi GEMINI_API_KEY, atau BOZROUTER_API_KEY + BOZROUTER_WEB_DISCOVERY=true)",
      ];
    }
    this._rollDayIfNeeded();
    const modelLabel =
      provider === "bozrouter"
        ? `BozRouter/${this._modelName(provider)} tanpa live search`
        : `Gemini/${this._modelName(provider)} + Google Search`;
    return [
      true,
      `Aktif (${modelLabel} tiap ${this.settings.geminiWebSearchIntervalSeconds}s | ${this._searchCallsToday}/${this.settings.geminiMaxDailySearches} hari ini)`,
    ];
  }

  static isPromisingForAi(post) {
    const text = String(post?.text || "");
    if (text.trim().length < 15) return false;
    const low = text.toLowerCase();
    if (!low.includes("claude") && !low.includes("anthropic")) return false;
    return AI_CUE_KEYWORDS.some((kw) => low.includes(kw));
  }

  async _callBozRouterChat({
    messages,
    temperature = 0,
    maxTokens = 256,
    jsonMode = false,
  }) {
    if (!this.settings.bozrouterApiKey) return "";
    if (Date.now() < this._cooldownUntilMs) return "";

    const url = `${this._bozrouterBaseUrl()}/chat/completions`;
    const baseBody = {
      model: this._modelName("bozrouter"),
      messages,
      temperature,
      max_tokens: maxTokens,
      stream: false,
    };

    const doRequest = async (body) => {
      const resp = await this._fetch(url, {
        method: "POST",
        signal: AbortSignal.timeout(
          Math.max(10_000, (this.settings.requestTimeoutSeconds || 15) * 1000)
        ),
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${this.settings.bozrouterApiKey}`,
        },
        body: JSON.stringify(body),
      });
      if ([429, 503].includes(resp.status)) {
        this._cooldownUntilMs = Date.now() + 120_000;
        throw new Error(`BozRouter rate-limit/unavailable (HTTP ${resp.status})`);
      }
      if (!resp.ok) {
        const errText = await resp.text().catch(() => "");
        const err = new Error(
          `BozRouter HTTP ${resp.status}: ${errText.slice(0, 180)}`
        );
        err.status = resp.status;
        err.body = errText;
        throw err;
      }
      return resp.json();
    };

    let payload;
    try {
      payload = await doRequest(
        jsonMode
          ? {
              ...baseBody,
              response_format: { type: "json_object" },
            }
          : baseBody
      );
    } catch (err) {
      // Some routed models reject response_format; retry once without it.
      if (
        jsonMode &&
        err?.status === 400 &&
        /response_format|json/i.test(String(err.body || ""))
      ) {
        payload = await doRequest(baseBody);
      } else {
        throw err;
      }
    }

    const content = payload?.choices?.[0]?.message?.content;
    if (typeof content === "string") return content.trim();
    if (Array.isArray(content)) {
      return content
        .map((part) => (typeof part === "string" ? part : part?.text || ""))
        .join("")
        .trim();
    }
    return "";
  }

  async _callGenerateContent(body) {
    if (!this.settings.geminiApiKey) return null;
    if (Date.now() < this._cooldownUntilMs) return null;

    const model = encodeURIComponent(this._modelName("gemini"));
    const url = `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent?key=${encodeURIComponent(
      this.settings.geminiApiKey
    )}`;

    const resp = await this._fetch(url, {
      method: "POST",
      signal: AbortSignal.timeout(
        Math.max(10_000, (this.settings.requestTimeoutSeconds || 15) * 1000)
      ),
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
    const provider = this._extractionProvider();
    if (!provider || !this.settings.geminiAiExtractor) return [];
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

    let rawText = "";
    try {
      if (provider === "bozrouter") {
        rawText = await this._callBozRouterChat({
          messages: [
            {
              role: "system",
              content:
                "You extract referral URLs carefully and return strict JSON only. Never invent codes or URLs.",
            },
            { role: "user", content: prompt },
          ],
          temperature: 0,
          maxTokens: 256,
          jsonMode: true,
        });
      } else {
        const payload = await this._callGenerateContent({
          contents: [{ parts: [{ text: prompt }] }],
          generationConfig: {
            temperature: 0,
            maxOutputTokens: 256,
            responseMimeType: "application/json",
          },
        });
        rawText = payload?.candidates?.[0]?.content?.parts?.[0]?.text || "";
      }
    } catch (err) {
      console.warn(`[ai] AI extractor skipped: ${err?.message || err}`);
      return [];
    }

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
    if (!this.settings.geminiWebDiscovery) return [];
    const provider = this._discoveryProvider();
    if (!provider) return [];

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

    if (provider === "bozrouter") {
      const prompt = [
        `List public pages or posts that may share active Claude referral or guest pass links matching: ${queryList}.`,
        "Return up to 10 findings as a JSON array of objects with fields: post_url, referral_url, author, snippet.",
        "Only include URLs you are confident actually exist; never invent referral codes or fake post URLs.",
        "Output strict JSON only.",
      ].join("\n");
      const rawText = await this._callBozRouterChat({
        messages: [
          {
            role: "system",
            content:
              "You are a careful research assistant. Return strict JSON only and never fabricate URLs or codes.",
          },
          { role: "user", content: prompt },
        ],
        temperature: 0,
        maxTokens: 700,
        jsonMode: false,
      });
      if (!rawText) return [];
      return GeminiAgent.parseDiscoveryFromText(rawText, "bozrouter-discovery");
    }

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

  static _parseDiscoveryJsonItems(partsText, sourceContext, seen) {
    const posts = [];
    const jsonMatch = /\[[\s\S]*\]/.exec(stripCodeFences(partsText));
    if (!jsonMatch) return posts;
    try {
      const items = JSON.parse(jsonMatch[0]);
      if (!Array.isArray(items)) return posts;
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
          sourceContext,
          createdAt: new Date(),
        });
      }
    } catch {
      // Fall through to grounding chunks / empty result.
    }
    return posts;
  }

  static parseDiscoveryFromText(rawText, sourceContext = "gemini-search") {
    const seen = new Set();
    return GeminiAgent._parseDiscoveryJsonItems(
      String(rawText || ""),
      sourceContext,
      seen
    );
  }

  static parseDiscoveryResponse(payload) {
    const candidate = payload?.candidates?.[0] || {};
    const partsText = (candidate?.content?.parts || [])
      .map((p) => p?.text || "")
      .join("\n")
      .trim();

    const seen = new Set();
    const posts = GeminiAgent._parseDiscoveryJsonItems(
      partsText,
      "gemini-search",
      seen
    );

    // Also harvest groundingMetadata chunks + raw text URLs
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

  async probeBozRouter() {
    if (!this.settings.bozrouterApiKey) {
      throw new Error("BOZROUTER_API_KEY belum diisi di .env");
    }
    const url = `${this._bozrouterBaseUrl()}/models`;
    const resp = await this._fetch(url, {
      method: "GET",
      signal: AbortSignal.timeout(
        Math.max(10_000, (this.settings.requestTimeoutSeconds || 15) * 1000)
      ),
      headers: { Authorization: `Bearer ${this.settings.bozrouterApiKey}` },
    });
    const bodyText = await resp.text();
    if (!resp.ok) {
      throw new Error(
        `GET ${url} -> HTTP ${resp.status}: ${bodyText.slice(0, 180)}`
      );
    }
    let payload;
    try {
      payload = JSON.parse(bodyText);
    } catch {
      throw new Error("Respons /models bukan JSON yang valid");
    }
    const models = (payload?.data || []).map((m) => m.id).filter(Boolean);
    const reply = await this._callBozRouterChat({
      messages: [{ role: "user", content: "Reply with exactly: OK" }],
      temperature: 0,
      maxTokens: 16,
    });
    return { models, reply, model: this._modelName("bozrouter") };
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
