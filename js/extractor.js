const URL_IN_TEXT_RE =
  /(?:https?:\/\/)?(?:www\.)?(?:claude\.ai|anthropic\.com|t\.co|bit\.ly|tinyurl\.com|l\.threads\.(?:net|com)|l\.facebook\.com|l\.instagram\.com|out\.reddit\.com)\/[^\s<>"'\)\]]+/gi;

const GENERIC_URL_RE = /https?:\/\/[^\s<>"'\)\]]+/gi;

const STRONG_REFERRAL_PATTERNS = [
  /^https?:\/\/(?:www\.)?claude\.ai\/(?:referral|referrals|invite|invites|redeem|pass|gift)\/[A-Za-z0-9_\-]{4,}(?:[/?=&.%+][A-Za-z0-9_\-/?=&.%+]*)?$/i,
  /^https?:\/\/(?:www\.)?anthropic\.com\/(?:referral|referrals|invite|invites)\/[A-Za-z0-9_\-]{4,}(?:[/?=&.%+][A-Za-z0-9_\-/?=&.%+]*)?$/i,
];

const REFERRAL_QUERY_KEYS = new Set([
  "ref",
  "referral",
  "referral_code",
  "invite",
  "invite_code",
  "pass",
  "guest_pass",
  "code",
]);

const IGNORED_CLAUDE_PATHS = new Set([
  "",
  "/",
  "/new",
  "/login",
  "/signup",
  "/chats",
  "/settings",
  "/pricing",
  "/download",
  "/upgrade",
  "/terms",
  "/privacy",
  "/referral",
  "/referrals",
  "/invite",
  "/invites",
  "/redeem",
  "/pass",
  "/gift",
]);

const SHORT_LINK_DOMAINS = new Set([
  "t.co",
  "bit.ly",
  "tinyurl.com",
  "ow.ly",
  "buff.ly",
  "is.gd",
  "shorturl.at",
]);

const REDIRECT_WRAPPER_DOMAINS = new Map([
  ["l.threads.net", "u"],
  ["l.threads.com", "u"],
  ["l.facebook.com", "u"],
  ["lm.facebook.com", "u"],
  ["l.instagram.com", "u"],
  ["out.reddit.com", "url"],
]);

const REFERRAL_CONTEXT_KEYWORDS = [
  "referral",
  "refferal",
  "referal",
  "reff",
  "invite",
  "guest pass",
  "free pass",
  "pass",
  "redeem",
  "kode",
  "code",
];

const TRACKING_QUERY_PARAMS = new Set([
  "utm_source",
  "utm_medium",
  "utm_campaign",
  "utm_term",
  "utm_content",
  "fbclid",
  "igshid",
  "s",
  "t",
]);

const REL_AGE_RE =
  /(?:^|\s)(\d+)\s*(s|sec|secs|m|min|mins|h|hr|hrs|d|w|y|detik|menit|jam|hari|minggu)(?:\s|$)/i;
const SLASH_DATE_RE = /(?:^|\s)(\d{1,2})\/(\d{1,2})\/(\d{2,4})(?:\s|$)/;
const MONTH_DAY_RE =
  /(?:^|\s)(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{1,2})(?:,?\s+(\d{4}))?(?:\s|$)/i;
const MONTH_MAP = {
  jan: 0,
  feb: 1,
  mar: 2,
  apr: 3,
  may: 4,
  jun: 5,
  jul: 6,
  aug: 7,
  sep: 8,
  oct: 9,
  nov: 10,
  dec: 11,
};

export function cleanUrl(rawUrl) {
  let url = String(rawUrl || "")
    .trim()
    .replace(/[.,;:!?"'»›）】]+$/, "");
  if (!url) return "";
  if (!/^https?:\/\//i.test(url)) {
    url = `https://${url}`;
  }
  return url;
}

export function unwrapRedirectUrl(url) {
  let cleaned = cleanUrl(url);
  if (!cleaned) return "";
  for (let i = 0; i < 3; i += 1) {
    let parsed;
    try {
      parsed = new URL(cleaned);
    } catch {
      break;
    }
    const host = parsed.hostname.toLowerCase();
    const paramName = REDIRECT_WRAPPER_DOMAINS.get(host);
    if (!paramName) break;
    const target = parsed.searchParams.get(paramName);
    if (!target) break;
    cleaned = cleanUrl(target);
  }
  return cleaned;
}

export function normalizeReferralUrl(url) {
  const unwrapped = unwrapRedirectUrl(url);
  if (!unwrapped) return "";
  let parsed;
  try {
    parsed = new URL(unwrapped);
  } catch {
    return "";
  }
  let host = parsed.hostname.toLowerCase();
  if (host.startsWith("www.")) host = host.slice(4);

  const kept = [];
  if (parsed.search) {
    for (const pair of parsed.search.slice(1).split("&")) {
      if (!pair) continue;
      const key = pair.split("=", 1)[0].toLowerCase();
      if (!TRACKING_QUERY_PARAMS.has(key)) kept.push(pair);
    }
  }
  const pathStr = parsed.pathname.replace(/\/+$/, "") || "/";
  const qs = kept.length ? `?${kept.join("&")}` : "";
  return `https://${host}${pathStr}${qs}`;
}

export function isShortLink(url) {
  try {
    const parsed = new URL(cleanUrl(url));
    const host = parsed.hostname.toLowerCase().replace(/^www\./, "");
    return SHORT_LINK_DOMAINS.has(host);
  } catch {
    return false;
  }
}

export function unmaskObfuscatedText(text) {
  let s = String(text || "");
  s = s.replace(/\bhxxps?:\/\//gi, "https://");
  s = s.replace(/claude\s*(?:\[\.\]|\(dot\)|\s+dot\s+)\s*ai/gi, "claude.ai");
  s = s.replace(
    /anthropic\s*(?:\[\.\]|\(dot\)|\s+dot\s+)\s*com/gi,
    "anthropic.com"
  );
  s = s.replace(
    /(claude\.ai|anthropic\.com)\s*\/\s*(referral|referrals|invite|invites|redeem|pass|gift)\s*\/\s*([A-Za-z0-9_\-]{4,})/gi,
    "$1/$2/$3"
  );
  return s;
}

export function extractCandidateUrls(text, extraUrls = []) {
  const seen = new Set();
  const results = [];
  const normalizedText = unmaskObfuscatedText(text);
  const rawItems = [
    ...(extraUrls || []),
    ...(normalizedText.match(GENERIC_URL_RE) || []),
    ...(normalizedText.match(URL_IN_TEXT_RE) || []),
  ];

  for (const raw of rawItems) {
    const unwrapped = unwrapRedirectUrl(raw);
    if (unwrapped && !seen.has(unwrapped)) {
      seen.add(unwrapped);
      results.push(unwrapped);
    }
  }
  return results;
}

export function isClaudeReferralUrl(
  url,
  postText = "",
  strictUrlOnly = false,
  extraPatterns = []
) {
  const cleaned = unwrapRedirectUrl(url);
  if (!cleaned || cleaned.includes("…") || cleaned.includes("...")) return false;

  for (const pat of STRONG_REFERRAL_PATTERNS) {
    if (pat.test(cleaned)) return true;
  }
  for (const pat of extraPatterns) {
    if (pat.test(cleaned)) return true;
  }

  let parsed;
  try {
    parsed = new URL(cleaned);
  } catch {
    return false;
  }
  const host = parsed.hostname.toLowerCase().replace(/^www\./, "");
  if (host !== "claude.ai" && host !== "anthropic.com") return false;

  for (const k of parsed.searchParams.keys()) {
    if (REFERRAL_QUERY_KEYS.has(k.toLowerCase())) return true;
  }

  if (strictUrlOnly) return false;

  const pathClean = parsed.pathname.replace(/\/+$/, "");
  if (IGNORED_CLAUDE_PATHS.has(pathClean.toLowerCase())) return false;

  const loweredText = String(postText || "").toLowerCase();
  const hasClaude =
    loweredText.includes("claude") ||
    loweredText.includes("anthropic") ||
    host === "claude.ai";
  const hasRefKeyword = REFERRAL_CONTEXT_KEYWORDS.some((kw) =>
    loweredText.includes(kw)
  );
  return hasClaude && hasRefKeyword && pathClean.length >= 4;
}

export function compileExtraPatterns(rawPatterns = []) {
  const compiled = [];
  for (const raw of rawPatterns) {
    try {
      compiled.push(new RegExp(raw, "i"));
    } catch {
      // ignore invalid regex
    }
  }
  return compiled;
}

export function makeSnippet(text, maxLen = 220) {
  const collapsed = String(text || "").replace(/\s+/g, " ").trim();
  if (collapsed.length <= maxLen) return collapsed;
  return `${collapsed.slice(0, maxLen - 1).trimEnd()}…`;
}

export function parseSocialTimestamp(
  datetimeStr = "",
  fallbackHeader = "",
  now = new Date()
) {
  const raw = String(datetimeStr || "").trim();
  if (raw) {
    const ms = Date.parse(raw);
    if (!Number.isNaN(ms) && /\d{4}/.test(raw)) {
      return new Date(ms);
    }
  }

  const probe = `${raw} ${String(fallbackHeader || "").slice(0, 60)}`.trim();
  if (!probe) return null;

  const low = probe.toLowerCase();
  if (
    low.includes("just now") ||
    low.includes("baru saja") ||
    /(?:^|\s)now(?:\s|$)/.test(low)
  ) {
    return now;
  }

  const relMatch = REL_AGE_RE.exec(probe);
  if (relMatch) {
    const val = Number.parseInt(relMatch[1], 10);
    const unit = relMatch[2].toLowerCase();
    const nowMs = now.getTime();
    if (["s", "sec", "secs", "detik"].includes(unit))
      return new Date(nowMs - val * 1000);
    if (["m", "min", "mins", "menit"].includes(unit))
      return new Date(nowMs - val * 60_000);
    if (["h", "hr", "hrs", "jam"].includes(unit))
      return new Date(nowMs - val * 3_600_000);
    if (["d", "hari"].includes(unit))
      return new Date(nowMs - val * 86_400_000);
    if (["w", "minggu"].includes(unit))
      return new Date(nowMs - val * 7 * 86_400_000);
    if (unit === "y") return new Date(nowMs - val * 365 * 86_400_000);
  }

  const slashMatch = SLASH_DATE_RE.exec(probe);
  if (slashMatch) {
    const a = Number.parseInt(slashMatch[1], 10);
    const b = Number.parseInt(slashMatch[2], 10);
    const yRaw = Number.parseInt(slashMatch[3], 10);
    const year = yRaw < 100 ? 2000 + yRaw : yRaw;
    const candidates = [];
    for (const [m, d] of [
      [a, b],
      [b, a],
    ]) {
      if (m >= 1 && m <= 12 && d >= 1 && d <= 31) {
        const dt = new Date(Date.UTC(year, m - 1, d));
        if (dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d) {
          candidates.push(dt);
        }
      }
    }
    if (candidates.length > 0) {
      const limit = now.getTime() + 86_400_000;
      const past = candidates.filter((c) => c.getTime() <= limit);
      if (past.length > 0) {
        return past.sort((x, y) => y.getTime() - x.getTime())[0];
      }
      return candidates[0];
    }
  }

  const mdMatch = MONTH_DAY_RE.exec(probe);
  if (mdMatch) {
    const month = MONTH_MAP[mdMatch[1].toLowerCase()];
    const day = Number.parseInt(mdMatch[2], 10);
    let year = mdMatch[3] ? Number.parseInt(mdMatch[3], 10) : now.getUTCFullYear();
    let dt = new Date(Date.UTC(year, month, day));
    if (!mdMatch[3] && dt.getTime() > now.getTime() + 2 * 86_400_000) {
      dt = new Date(Date.UTC(year - 1, month, day));
    }
    return dt;
  }

  return null;
}

export function isPostFresh(
  post,
  maxAgeHours = 0,
  maxAgeMinutes = null,
  now = new Date()
) {
  const limitMinutes =
    maxAgeMinutes !== null && maxAgeMinutes !== undefined
      ? maxAgeMinutes
      : Math.max(0, maxAgeHours) * 60;
  if (limitMinutes <= 0) return true;

  let created = post.createdAt ? new Date(post.createdAt) : null;
  if (!created || Number.isNaN(created.getTime())) {
    const headerPart = (String(post.text || "").split(/\r?\n/)[0] || "").slice(
      0,
      60
    );
    created = parseSocialTimestamp("", headerPart, now);
  }
  if (!created) return true;

  return now.getTime() - created.getTime() <= limitMinutes * 60_000;
}

export function extractMatchesFromPost(
  post,
  strictUrlOnly = false,
  extraPatterns = []
) {
  const candidates = extractCandidateUrls(post.text, post.candidateUrls);
  const seenNorm = new Set();
  const matches = [];

  for (const url of candidates) {
    if (!isClaudeReferralUrl(url, post.text, strictUrlOnly, extraPatterns)) {
      continue;
    }
    const norm = normalizeReferralUrl(url);
    if (!norm || seenNorm.has(norm)) continue;
    seenNorm.add(norm);
    matches.push({
      id: null,
      platform: post.platform,
      postId: post.postId,
      postUrl: post.postUrl,
      referralUrl: norm,
      author: post.author || "unknown",
      snippet: makeSnippet(post.text),
      sourceContext: post.sourceContext || "",
      foundAt: new Date().toISOString(),
      linkStatus: "unknown",
      statusReason: "",
      lastCheckedAt: null,
    });
  }
  return matches;
}
