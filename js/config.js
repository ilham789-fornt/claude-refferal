import fs from "node:fs";
import path from "node:path";

function loadDotenvFallback(envPath) {
  if (!fs.existsSync(envPath)) return;
  const content = fs.readFileSync(envPath, "utf8");
  for (const rawLine of content.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#") || !line.includes("=")) continue;
    const eqIdx = line.indexOf("=");
    const key = line.slice(0, eqIdx).trim();
    let val = line.slice(eqIdx + 1).trim();
    if (
      (val.startsWith('"') && val.endsWith('"')) ||
      (val.startsWith("'") && val.endsWith("'"))
    ) {
      val = val.slice(1, -1);
    }
    if (!(key in process.env)) {
      process.env[key] = val;
    }
  }
}

function getBool(name, defaultVal) {
  const raw = process.env[name];
  if (raw === undefined || raw === "") return defaultVal;
  return ["1", "true", "yes", "on"].includes(raw.trim().toLowerCase());
}

function getInt(name, defaultVal, minimum = 0) {
  const raw = process.env[name];
  if (raw === undefined || !raw.trim()) return defaultVal;
  const parsed = Number.parseInt(raw.trim(), 10);
  if (Number.isNaN(parsed)) return defaultVal;
  return Math.max(minimum, parsed);
}

function getCsv(name, defaultList) {
  const raw = process.env[name];
  if (raw === undefined || !raw.trim()) return [...defaultList];
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

function getJsonSessions(name) {
  const raw = (process.env[name] || "").trim();
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    const list =
      parsed && !Array.isArray(parsed) && Array.isArray(parsed.sessions)
        ? parsed.sessions
        : parsed;
    return Array.isArray(list)
      ? list.filter((item) => item && typeof item === "object")
      : [];
  } catch {
    return [];
  }
}

function getProxyPool(name) {
  const raw = (process.env[name] || "").trim();
  if (!raw) return [];
  if (raw.startsWith("[")) {
    try {
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed)
        ? parsed.map((item) => String(item || "").trim()).filter(Boolean)
        : [];
    } catch {
      return [];
    }
  }
  return raw
    .split(/[\n,]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

export function loadSettings(envFile = ".env") {
  const resolved = path.resolve(envFile);
  loadDotenvFallback(resolved);

  const allowedChatIds = new Set();
  for (const idStr of getCsv("TELEGRAM_ALLOWED_CHAT_IDS", [])) {
    const n = Number(idStr);
    if (Number.isSafeInteger(n)) allowedChatIds.add(n);
  }

  const chatIdRaw = (process.env.TELEGRAM_CHAT_ID || "").trim() || null;
  if (chatIdRaw) {
    const n = Number(chatIdRaw);
    if (Number.isSafeInteger(n)) allowedChatIds.add(n);
  }

  const extraRegexRaw = (process.env.EXTRA_REFERRAL_REGEX || "").trim();
  const extraReferralRegex = extraRegexRaw
    ? extraRegexRaw
        .split("||")
        .map((s) => s.trim())
        .filter(Boolean)
    : [];

  const maxAgeHours = getInt("MAX_POST_AGE_HOURS", 1, 0);
  const maxAgeMinutes = getInt(
    "MAX_POST_AGE_MINUTES",
    process.env.MAX_POST_AGE_HOURS ? maxAgeHours * 60 : 15,
    0
  );

  // Use a dedicated JSON store path next to DB_PATH (e.g. data/referrals.json)
  const dbPathRaw = (process.env.DB_PATH || "data/referrals.db").trim();
  const storePath =
    process.env.NODE_STORE_PATH?.trim() ||
    (dbPathRaw.endsWith(".db")
      ? dbPathRaw.slice(0, -3) + "_store.json"
      : `${dbPathRaw}.json`);

  return {
    telegramBotToken: (process.env.TELEGRAM_BOT_TOKEN || "").trim(),
    telegramChatId: chatIdRaw,
    telegramAllowedChatIds: allowedChatIds,

    pollIntervalSeconds: getInt("POLL_INTERVAL_SECONDS", 6, 3),
    maxInitialNotifications: getInt("MAX_INITIAL_NOTIFICATIONS", 5, 0),
    maxPostAgeHours: maxAgeHours,
    maxPostAgeMinutes: maxAgeMinutes,
    fastMode: getBool("FAST_MODE", true),
    secondaryScanIntervalSeconds: getInt("SECONDARY_SCAN_INTERVAL_SECONDS", 45, 10),
    linkCheckTimeoutSeconds: getInt("LINK_CHECK_TIMEOUT_SECONDS", 4, 2),
    dedupByReferralUrl: getBool("DEDUP_BY_REFERRAL_URL", true),
    referralStrictUrlOnly: getBool("REFERRAL_STRICT_URL_ONLY", true),
    extraReferralRegex,
    searchQueries: getCsv("SEARCH_QUERIES", [
      "https://claude.ai/referral/",
      "claude.ai/referral",
    ]),

    storePath,

    redditEnabled: getBool("REDDIT_ENABLED", true),
    redditUserAgent: (
      process.env.REDDIT_USER_AGENT || "ClaudeReferralMonitor/1.0 (by /u/claude_finder)"
    ).trim(),
    redditSubreddits: getCsv("REDDIT_SUBREDDITS", [
      "ClaudeAI",
      "Anthropic",
      "ClaudeCode",
      "referralcodes",
      "artificial",
    ]),
    redditClientId: (process.env.REDDIT_CLIENT_ID || "").trim() || null,
    redditClientSecret: (process.env.REDDIT_CLIENT_SECRET || "").trim() || null,

    xEnabled: getBool("X_ENABLED", true),
    xBearerToken: (process.env.X_BEARER_TOKEN || "").trim() || null,
    xUsername: (process.env.X_USERNAME || "").trim() || null,
    xPassword: (process.env.X_PASSWORD || "").trim() || null,
    xEmail: (process.env.X_EMAIL || "").trim() || null,
    xAuthToken: (process.env.X_AUTH_TOKEN || "").trim() || null,
    xCt0: (process.env.X_CT0 || "").trim() || null,
    xStorageStatePath: (
      process.env.X_STORAGE_STATE_PATH || "auth_states/x_state.json"
    ).trim(),
    xNitterBaseUrl: (process.env.X_NITTER_BASE_URL || "").trim().replace(/\/+$/, "") || null,
    xScanHome: getBool("X_SCAN_HOME", true),
    xWatchProfiles: getCsv("X_WATCH_PROFILES", []).map((p) => p.replace(/^@/, "")),
    xSessions: getJsonSessions("X_SESSION_POOL"),
    xProxies: getProxyPool("X_PROXY_POOL"),

    threadsEnabled: getBool("THREADS_ENABLED", true),
    threadsAccessToken: (process.env.THREADS_ACCESS_TOKEN || "").trim() || null,
    threadsUsername: (process.env.THREADS_USERNAME || "").trim() || null,
    threadsPassword: (process.env.THREADS_PASSWORD || "").trim() || null,
    threadsSessionid: (process.env.THREADS_SESSIONID || "").trim() || null,
    threadsCsrftoken: (process.env.THREADS_CSRFTOKEN || "").trim() || null,
    threadsDsUserId: (process.env.THREADS_DS_USER_ID || "").trim() || null,
    threadsStorageStatePath: (
      process.env.THREADS_STORAGE_STATE_PATH || "auth_states/threads_state.json"
    ).trim(),
    threadsScanHome: getBool("THREADS_SCAN_HOME", true),
    threadsWatchProfiles: getCsv("THREADS_WATCH_PROFILES", []).map((p) =>
      p.replace(/^@/, "")
    ),
    threadsSessions: getJsonSessions("THREADS_SESSION_POOL"),
    threadsProxies: getProxyPool("THREADS_PROXY_POOL"),
    sessionCooldownSeconds: getInt("SESSION_COOLDOWN_SECONDS", 300, 30),

    webSearchFallback: getBool("WEB_SEARCH_FALLBACK", true),
    playwrightHeadless: getBool("PLAYWRIGHT_HEADLESS", true),
    playwrightExecutablePath: (process.env.PLAYWRIGHT_EXECUTABLE_PATH || "").trim() || null,
    requestTimeoutSeconds: getInt("REQUEST_TIMEOUT_SECONDS", 15, 3),
    resolveShortUrls: getBool("RESOLVE_SHORT_URLS", true),

    autoCheckLinks: getBool("AUTO_CHECK_LINKS", true),
    notifyUsedLinks: getBool("NOTIFY_USED_LINKS", true),
    recheckIntervalSeconds: getInt("RECHECK_INTERVAL_SECONDS", 300, 30),
    recheckBatchSize: getInt("RECHECK_BATCH_SIZE", 5, 1),
    notifyStatusChanges: getBool("NOTIFY_STATUS_CHANGES", true),

    blueskyEnabled: getBool("BLUESKY_ENABLED", true),
    blueskyJetstreamUrl: (
      process.env.BLUESKY_JETSTREAM_URL ||
      "wss://jetstream2.us-east.bsky.network/subscribe?wantedCollections=app.bsky.feed.post"
    ).trim(),
    bskyIdentifier: (process.env.BSKY_IDENTIFIER || "").trim() || null,
    bskyAppPassword: (process.env.BSKY_APP_PASSWORD || "").trim() || null,

    hackernewsEnabled: getBool("HACKERNEWS_ENABLED", true),
    mastodonEnabled: getBool("MASTODON_ENABLED", true),
    mastodonInstances: getCsv("MASTODON_INSTANCES", [
      "mastodon.social",
      "fosstodon.org",
      "hachyderm.io",
    ]),
    githubEnabled: getBool("GITHUB_ENABLED", true),
    githubToken: (process.env.GITHUB_TOKEN || "").trim() || null,

    // BozRouter / OpenAI-compatible gateway (optional, preferred over Gemini when set)
    bozrouterApiKey: (process.env.BOZROUTER_API_KEY || "").trim() || null,
    bozrouterBaseUrl: (
      process.env.BOZROUTER_BASE_URL || "https://api.bozrouter.com/v1"
    )
      .trim()
      .replace(/\/+$/, ""),
    bozrouterModel: (
      process.env.BOZROUTER_MODEL || "deepseek-v4.1-flash-1214"
    ).trim(),
    bozrouterWebDiscovery: getBool("BOZROUTER_WEB_DISCOVERY", false),

    geminiApiKey: (process.env.GEMINI_API_KEY || "").trim() || null,
    geminiModel: (process.env.GEMINI_MODEL || "gemini-2.5-flash-lite").trim(),
    geminiAiExtractor: getBool("GEMINI_AI_EXTRACTOR", true),
    geminiMaxDailyCalls: getInt("GEMINI_MAX_DAILY_CALLS", 300, 1),
    geminiWebDiscovery: getBool("GEMINI_WEB_DISCOVERY", true),
    geminiWebSearchIntervalSeconds: getInt(
      "GEMINI_WEB_SEARCH_INTERVAL_SECONDS",
      300,
      60
    ),
    geminiMaxDailySearches: getInt("GEMINI_MAX_DAILY_SEARCHES", 40, 1),
  };
}
