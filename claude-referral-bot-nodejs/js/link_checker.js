import { LinkStatus } from "./models.js";

const ANTI_BOT_BODY_MARKERS = [
  "just a moment...",
  "attention required! | cloudflare",
  "verify you are human",
  "checking your browser before accessing",
  "challenges.cloudflare.com",
  "cf-turnstile",
  "g-recaptcha",
  "hcaptcha",
  "enable javascript and cookies to continue",
];

const USED_OR_EXPIRED_PHRASES = [
  "already been redeemed",
  "already redeemed",
  "already been claimed",
  "already claimed",
  "already been used",
  "already used",
  "already accepted",
  "referral has expired",
  "invite has expired",
  "link has expired",
  "pass has expired",
  "offer has expired",
  "has expired",
  "expired referral",
  "expired invite",
  "no longer valid",
  "is not valid",
  "not a valid referral",
  "invalid referral",
  "invalid invite",
  "invalid code",
  "not found",
  "limit has been reached",
  "limit reached",
  "maximum number of redemptions",
  "all invites have been claimed",
  "all passes have been claimed",
  "redemption limit",
  "no longer available",
  "unavailable",
];

const AVAILABLE_PHRASES = [
  "you've been invited",
  "you have been invited",
  "invited you to try claude",
  "invited you to claude",
  "accept invite",
  "accept invitation",
  "claim your",
  "claim invite",
  "claim referral",
  "claim pass",
  "redeem your",
  "redeem invite",
  "redeem pass",
  "redeem referral",
  "free month of claude",
  "free trial",
  "guest pass",
];

const ERROR_QUERY_VALUES = new Set([
  "expired",
  "used",
  "redeemed",
  "invalid",
  "claimed",
  "limit_reached",
  "not_found",
]);

export function extractVisibleText(htmlBody) {
  const parts = [];
  const rawHtml = String(htmlBody || "");
  const metaTagRe = /<meta\b([^>]*)>/gi;
  const metaKeyRe =
    /(?:name|property)\s*=\s*(?:"(?:description|og:title|og:description|twitter:title|twitter:description)"|'(?:description|og:title|og:description|twitter:title|twitter:description)')/i;
  const metaContentRe = /content\s*=\s*(?:"([^"]*)"|'([^']*)')/i;

  let m;
  while ((m = metaTagRe.exec(rawHtml)) !== null) {
    const attrs = m[1];
    if (!metaKeyRe.test(attrs)) continue;
    const cm = metaContentRe.exec(attrs);
    if (cm) {
      const val = (cm[1] ?? cm[2] ?? "").trim();
      if (val) parts.push(val);
    }
  }

  const stripped = rawHtml
    .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, " ")
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, " ")
    .replace(/<noscript\b[^>]*>[\s\S]*?<\/noscript>/gi, " ")
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();

  if (stripped) parts.push(stripped);
  return parts.join(" ");
}

function hasAntiBotChallenge(statusCode, rawBody, headers = {}) {
  const lowerHeaders = {};
  for (const [k, v] of Object.entries(headers || {})) {
    lowerHeaders[k.toLowerCase()] = String(v || "").toLowerCase();
  }
  if (lowerHeaders["cf-mitigated"] === "challenge") return true;
  const lowerBody = String(rawBody || "").toLowerCase();
  if (
    (statusCode === 403 || statusCode === 503) &&
    ((lowerHeaders.server || "").includes("cloudflare") ||
      lowerBody.includes("cloudflare") ||
      lowerBody.includes("captcha"))
  ) {
    return true;
  }
  return ANTI_BOT_BODY_MARKERS.some((marker) => lowerBody.includes(marker));
}

export function analyzePageText(
  statusCode,
  finalUrl,
  visibleText,
  rawBody = "",
  headers = {}
) {
  if (hasAntiBotChallenge(statusCode, rawBody || visibleText, headers)) {
    return {
      status: LinkStatus.UNKNOWN,
      reason: "Terhalang proteksi anti-bot/Cloudflare — tidak dapat dicek otomatis",
    };
  }
  if (statusCode === 404 || statusCode === 410) {
    return {
      status: LinkStatus.USED,
      reason: `Link tidak ditemukan / sudah tidak aktif (HTTP ${statusCode})`,
    };
  }
  if (statusCode === 429) {
    return {
      status: LinkStatus.UNKNOWN,
      reason: "Rate limit dari server saat mengecek (HTTP 429)",
    };
  }
  if (statusCode >= 500) {
    return {
      status: LinkStatus.UNKNOWN,
      reason: `Server bermasalah sementara (HTTP ${statusCode})`,
    };
  }

  let parsed;
  try {
    parsed = new URL(finalUrl);
  } catch {
    parsed = null;
  }
  const pathLower = parsed ? parsed.pathname.toLowerCase() : "";

  if (parsed) {
    for (const errKey of ["error", "status", "reason"]) {
      for (const val of parsed.searchParams.getAll(errKey)) {
        if (ERROR_QUERY_VALUES.has(val.toLowerCase())) {
          return {
            status: LinkStatus.USED,
            reason: `Redirect error status: ${val}`,
          };
        }
      }
    }
    if (
      ["/expired", "/invalid", "/error", "/404"].some((seg) =>
        pathLower.includes(seg)
      )
    ) {
      return {
        status: LinkStatus.USED,
        reason: `Redirect ke halaman tidak aktif (${parsed.pathname})`,
      };
    }
  }

  const lowerText = String(visibleText || "").replace(/\s+/g, " ").toLowerCase();

  for (const phrase of USED_OR_EXPIRED_PHRASES) {
    if (lowerText.includes(phrase)) {
      return {
        status: LinkStatus.USED,
        reason: `Terdeteksi keterangan: '${phrase}'`,
      };
    }
  }

  for (const phrase of AVAILABLE_PHRASES) {
    if (lowerText.includes(phrase)) {
      return {
        status: LinkStatus.AVAILABLE,
        reason: `Halaman undangan aktif ('${phrase}')`,
      };
    }
  }

  if (
    pathLower.includes("/login") ||
    pathLower.includes("/oauth") ||
    lowerText.includes("sign in to claude")
  ) {
    return {
      status: LinkStatus.UNKNOWN,
      reason: "Dialihkan ke halaman login — status perlu dicek manual",
    };
  }

  if (statusCode === 200 && !lowerText.trim()) {
    return {
      status: LinkStatus.UNKNOWN,
      reason: "Konten dirender via JS/SPA — cek manual",
    };
  }

  return {
    status: LinkStatus.UNKNOWN,
    reason: `Status halaman belum konklusif (HTTP ${statusCode})`,
  };
}

export class ClaudeLinkChecker {
  constructor(settings) {
    this.settings = settings;
    this._active = 0;
    this._queue = [];
  }

  async _acquire() {
    if (this._active < 3) {
      this._active += 1;
      return;
    }
    await new Promise((resolve) => this._queue.push(resolve));
    this._active += 1;
  }

  _release() {
    this._active -= 1;
    const next = this._queue.shift();
    if (next) next();
  }

  async checkUrl(url) {
    await this._acquire();
    try {
      const timeoutMs = (this.settings.linkCheckTimeoutSeconds || 4) * 1000;
      const resp = await fetch(url, {
        method: "GET",
        redirect: "follow",
        signal: AbortSignal.timeout(timeoutMs),
        headers: {
          "User-Agent":
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36",
          Accept: "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
          "Accept-Language": "en-US,en;q=0.9",
        },
      });
      const rawBody = await resp.text();
      const ct = (resp.headers.get("content-type") || "").toLowerCase();
      const visibleText = ct.includes("application/json")
        ? rawBody
        : extractVisibleText(rawBody);

      const headersObj = Object.fromEntries(resp.headers.entries());
      const { status, reason } = analyzePageText(
        resp.status,
        resp.url || url,
        visibleText,
        rawBody,
        headersObj
      );
      return {
        url,
        status,
        reason,
        checkedAt: new Date().toISOString(),
      };
    } catch (err) {
      return {
        url,
        status: LinkStatus.UNKNOWN,
        reason: `Gagal menghubungi URL (${err?.name || "Error"})`,
        checkedAt: new Date().toISOString(),
      };
    } finally {
      this._release();
    }
  }

  async close() {}
}
