import fs from "node:fs";
import {
  extractCandidateUrls,
  isShortLink,
  unwrapRedirectUrl,
} from "../extractor.js";

const META_REFRESH_RE =
  /http-equiv=["']?refresh["']?[^>]*content=["'][^"']*url=([^"'>\s]+)/i;
const JS_REPLACE_RE = /location\.replace\(\s*["']([^"']+)["']\s*\)/i;

const SHORT_URL_CACHE = new Map();
const SHORT_URL_CACHE_MAX = 2000;

export function decodeHtmlEntities(str) {
  return String(str || "")
    .replaceAll("&amp;", "&")
    .replaceAll("&lt;", "<")
    .replaceAll("&gt;", ">")
    .replaceAll("&quot;", '"')
    .replaceAll("&#39;", "'")
    .replaceAll("&#x2F;", "/");
}

export function extractRedirectFromHtml(body) {
  for (const pat of [META_REFRESH_RE, JS_REPLACE_RE]) {
    const m = pat.exec(String(body || ""));
    if (m) {
      const raw = decodeHtmlEntities(m[1])
        .replaceAll("\\/", "/")
        .replace(/^['"\s]+|['"\s]+$/g, "");
      if (/^https?:\/\//i.test(raw)) {
        return unwrapRedirectUrl(raw);
      }
    }
  }
  return null;
}

async function resolveSingleUrl(url, timeoutMs = 8000) {
  try {
    const resp = await fetch(url, {
      method: "GET",
      redirect: "follow",
      signal: AbortSignal.timeout(timeoutMs),
      headers: { "User-Agent": "curl/8.5.0" },
    });
    const finalUrl = unwrapRedirectUrl(resp.url || url);
    if (!isShortLink(finalUrl)) return finalUrl;

    const text = (await resp.text()).slice(0, 4096);
    const extracted = extractRedirectFromHtml(text);
    return extracted || finalUrl;
  } catch {
    return url;
  }
}

export async function resolvePostShortUrls(posts, timeoutMs = 8000) {
  const toResolve = new Set();
  const postCandidates = [];

  for (const post of posts) {
    const candidates = extractCandidateUrls(post.text, post.candidateUrls);
    postCandidates.push([post, candidates]);
    for (const u of candidates) {
      if (isShortLink(u) && !SHORT_URL_CACHE.has(u)) {
        toResolve.add(u);
      }
    }
  }

  if (toResolve.size > 0) {
    const list = [...toResolve];
    const concurrency = 5;
    for (let i = 0; i < list.length; i += concurrency) {
      const batch = list.slice(i, i + concurrency);
      const resolved = await Promise.all(
        batch.map((u) => resolveSingleUrl(u, timeoutMs))
      );
      if (SHORT_URL_CACHE.size > SHORT_URL_CACHE_MAX) {
        SHORT_URL_CACHE.clear();
      }
      batch.forEach((shortU, idx) => {
        SHORT_URL_CACHE.set(shortU, resolved[idx]);
      });
    }
  }

  for (const [post, candidates] of postCandidates) {
    const expanded = [...(post.candidateUrls || [])];
    const seen = new Set(expanded);
    for (const u of candidates) {
      const finalUrl = SHORT_URL_CACHE.get(u) || u;
      if (!seen.has(finalUrl)) {
        seen.add(finalUrl);
        expanded.push(finalUrl);
      }
    }
    post.candidateUrls = expanded;
  }
}

export function findBrowserExecutable(settings) {
  const candidates = [
    settings.playwrightExecutablePath,
    process.env.CHROME_PATH,
    process.env.CHROMIUM_PATH,
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
  ].filter(Boolean);

  for (const p of candidates) {
    if (fs.existsSync(p)) return p;
  }
  return null;
}

export const DESKTOP_CHROME_UA =
  "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36";

export async function launchPlaywrightBrowser(
  settings,
  headlessOverride = null,
  proxyConfig = null
) {
  const { chromium } = await import("playwright-core");
  const headless =
    headlessOverride === null ? settings.playwrightHeadless : headlessOverride;
  const args = ["--disable-blink-features=AutomationControlled", "--no-sandbox"];
  if (headless) {
    args.push("--headless=new");
  }
  const exePath = findBrowserExecutable(settings);
  const proxyOpt = proxyConfig ? { proxy: proxyConfig } : {};

  if (exePath) {
    return chromium.launch({
      headless,
      executablePath: exePath,
      args,
      ...proxyOpt,
    });
  }

  for (const channel of ["chrome", "chromium", undefined]) {
    try {
      const opts = { headless, args, ...proxyOpt };
      if (channel) opts.channel = channel;
      return await chromium.launch(opts);
    } catch {
      continue;
    }
  }

  throw new Error(
    "Playwright Chromium/Chrome tidak ditemukan di container ini (set PLAYWRIGHT_EXECUTABLE_PATH atau pakai Docker Chrome)."
  );
}
