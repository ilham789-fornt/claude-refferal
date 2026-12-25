import { parseSocialTimestamp } from "../extractor.js";
import { Platform } from "../models.js";
import { decodeHtmlEntities } from "./base.js";

const DDG_ANTIBOT_MARKERS = [
  "anomaly-modal",
  "bots use duckduckgo",
  "please complete the following challenge",
  "cc=captcha",
  "g-recaptcha",
];

function stripXmlTags(str) {
  return decodeHtmlEntities(
    String(str || "")
      .replace(/^<!\[CDATA\[([\s\S]*?)\]\]>$/, "$1")
      .replace(/<[^>]+>/g, " ")
      .replace(/\s+/g, " ")
      .trim()
  );
}

function getTagText(block, tagName) {
  const re = new RegExp(`<${tagName}\\b[^>]*>([\\s\\S]*?)<\\/${tagName}>`, "i");
  const m = re.exec(block);
  return m ? stripXmlTags(m[1]) : "";
}

export function unwrapBingUrl(rawUrl) {
  const url = String(rawUrl || "").trim();
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return url;
  }
  if (
    parsed.hostname.toLowerCase().includes("bing.com") &&
    parsed.pathname.startsWith("/ck/a")
  ) {
    const token = parsed.searchParams.get("u") || "";
    if (token.startsWith("a1")) {
      let b64 = token.slice(2).replace(/-/g, "+").replace(/_/g, "/");
      while (b64.length % 4 !== 0) b64 += "=";
      try {
        const decoded = Buffer.from(b64, "base64").toString("utf8");
        if (/^https?:\/\//i.test(decoded)) return decoded;
      } catch {
        // ignore invalid base64
      }
    }
  }
  return url;
}

function unwrapDdgHref(rawHref) {
  let href = decodeHtmlEntities(String(rawHref || "").trim());
  if (href.startsWith("//")) href = `https:${href}`;
  try {
    const parsed = new URL(href);
    if (
      parsed.hostname.includes("duckduckgo.com") &&
      parsed.pathname.startsWith("/l/")
    ) {
      const uddg = parsed.searchParams.get("uddg");
      if (uddg) return uddg;
    }
  } catch {
    return href;
  }
  return href;
}

function buildSocialPostFromResult(rawUrl, title, snippet, platform, pubDate = "") {
  const url = unwrapBingUrl(rawUrl).split("?")[0].trim();
  if (!url) return null;
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return null;
  }
  const host = parsed.hostname.toLowerCase().replace(/^www\./, "");

  let canonical = url;
  let postId = "";
  let author = "unknown";

  if (platform === Platform.X) {
    if ((host !== "x.com" && host !== "twitter.com") || !parsed.pathname.includes("/status/")) {
      return null;
    }
    canonical = url
      .replace("://twitter.com/", "://x.com/")
      .replace("://www.twitter.com/", "://x.com/");
    const parts = canonical.split("/status/");
    postId = parts[parts.length - 1].split("/")[0];
    author = `@${parts[0].replace(/\/+$/, "").split("/").pop()}`;
  } else if (platform === Platform.THREADS) {
    if ((host !== "threads.com" && host !== "threads.net") || !parsed.pathname.includes("/post/")) {
      return null;
    }
    postId = canonical.replace(/\/+$/, "").split("/").pop();
    author = canonical.includes("/@")
      ? `@${canonical.split("/@")[1].split("/")[0]}`
      : "unknown";
  } else {
    return null;
  }

  return {
    platform,
    postId,
    postUrl: canonical,
    author,
    text: `${title}\n${snippet}`.trim(),
    candidateUrls: [],
    sourceContext: "web-index",
    createdAt: pubDate ? parseSocialTimestamp(pubDate) : null,
  };
}

export function parseBingRssXml(xmlText, platform) {
  const posts = [];
  const seen = new Set();
  const itemRe = /<item\b[^>]*>([\s\S]*?)<\/item>/gi;
  let m;
  while ((m = itemRe.exec(String(xmlText || ""))) !== null) {
    const block = m[1];
    const title = getTagText(block, "title");
    const link = getTagText(block, "link");
    const description = getTagText(block, "description");
    const pubDate = getTagText(block, "pubDate");
    const post = buildSocialPostFromResult(link, title, description, platform, pubDate);
    if (post && !seen.has(post.postUrl)) {
      seen.add(post.postUrl);
      posts.push(post);
    }
  }
  return posts;
}

export function parseDuckDuckGoHtml(htmlText, platform) {
  const posts = [];
  const seen = new Set();
  const linkRe =
    /<a\b[^>]*class=["'][^"']*result__a[^"']*["'][^>]*href=["']([^"']+)["'][^>]*>([\s\S]*?)<\/a>/gi;
  const matches = [...String(htmlText || "").matchAll(linkRe)];

  for (let i = 0; i < matches.length; i += 1) {
    const curr = matches[i];
    const nextIdx = i + 1 < matches.length ? matches[i + 1].index : htmlText.length;
    const chunk = htmlText.slice(curr.index, nextIdx);
    const snipMatch =
      /class=["'][^"']*result__snippet[^"']*["'][^>]*>([\s\S]*?)<\/(?:a|div|span)>/i.exec(
        chunk
      );
    const url = unwrapDdgHref(curr[1]);
    const title = stripXmlTags(curr[2]);
    const snippet = snipMatch ? stripXmlTags(snipMatch[1]) : "";
    const post = buildSocialPostFromResult(url, title, snippet, platform);
    if (post && !seen.has(post.postUrl)) {
      seen.add(post.postUrl);
      posts.push(post);
    }
  }
  return posts;
}

export class WebIndexFallback {
  constructor(platform, minIntervalSeconds = 25) {
    this.platform = platform;
    this.minIntervalSeconds = minIntervalSeconds;
    this._lastRunMs = 0;
    this._ddgDisabledUntilMs = 0;
    this._bingCooldownUntilMs = 0;
    this._queryCursor = 0;
  }

  async _fetchBingRss(fullQuery, timeoutMs) {
    const now = Date.now();
    if (now < this._bingCooldownUntilMs) return null;
    try {
      const url = new URL("https://www.bing.com/search");
      url.searchParams.set("q", fullQuery);
      url.searchParams.set("format", "rss");
      url.searchParams.set("count", "20");
      const resp = await fetch(url, {
        signal: AbortSignal.timeout(timeoutMs),
        headers: {
          "User-Agent":
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/134.0.0.0 Safari/537.36",
          Accept: "application/rss+xml, application/xml, text/xml",
        },
      });
      if ([403, 429, 503].includes(resp.status)) {
        this._bingCooldownUntilMs = now + 300_000;
        return null;
      }
      if (!resp.ok) return null;
      const body = await resp.text();
      if (!body.slice(0, 500).toLowerCase().includes("<rss")) return null;
      return parseBingRssXml(body, this.platform);
    } catch {
      this._bingCooldownUntilMs = now + 180_000;
      return null;
    }
  }

  async _fetchDuckDuckGo(fullQuery, timeoutMs) {
    const now = Date.now();
    if (now < this._ddgDisabledUntilMs) return null;
    try {
      const resp = await fetch("https://html.duckduckgo.com/html/", {
        method: "POST",
        signal: AbortSignal.timeout(timeoutMs),
        headers: {
          Referer: "https://html.duckduckgo.com/",
          "Content-Type": "application/x-www-form-urlencoded",
          "User-Agent":
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/134.0.0.0 Safari/537.36",
        },
        body: new URLSearchParams({ q: fullQuery }),
      });
      if ([403, 429, 503].includes(resp.status)) {
        this._ddgDisabledUntilMs = now + 300_000;
        return null;
      }
      const body = await resp.text();
      const low = body.toLowerCase();
      if (DDG_ANTIBOT_MARKERS.some((m) => low.includes(m))) {
        this._ddgDisabledUntilMs = now + 600_000;
        return null;
      }
      return parseDuckDuckGoHtml(body, this.platform);
    } catch {
      this._ddgDisabledUntilMs = now + 1_800_000;
      return null;
    }
  }

  async fetch(queries, timeoutMs = 15000) {
    if (!queries || queries.length === 0) return [];
    const now = Date.now();
    if (this._lastRunMs && now - this._lastRunMs < this.minIntervalSeconds * 1000) {
      return [];
    }

    const query = queries[this._queryCursor % queries.length];
    this._queryCursor = (this._queryCursor + 1) % queries.length;
    this._lastRunMs = now;

    const siteFilter =
      this.platform === Platform.X
        ? "site:x.com"
        : "(site:threads.com OR site:threads.net)";
    const cleanQ = query.replace(/^https?:\/\//i, "").replace(/\/+$/, "");
    const queryExpr = cleanQ.includes("/") ? cleanQ : `"${cleanQ}"`;
    const fullQuery = `${siteFilter} ${queryExpr}`;

    const bingPosts = await this._fetchBingRss(fullQuery, timeoutMs);
    if (bingPosts !== null) return bingPosts;

    const ddgPosts = await this._fetchDuckDuckGo(fullQuery, timeoutMs);
    if (ddgPosts !== null) return ddgPosts;

    return [];
  }
}
