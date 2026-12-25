import path from "node:path";
import { pathToFileURL } from "node:url";
import { loadSettings } from "./config.js";
import {
  compileExtraPatterns,
  extractMatchesFromPost,
  isPostFresh,
} from "./extractor.js";
import { GeminiAgent, GeminiWebDiscoveryScraper } from "./gemini_agent.js";
import { platformLabel } from "./models.js";
import {
  BlueskyScraper,
  GitHubScraper,
  HackerNewsScraper,
  MastodonScraper,
  RedditScraper,
  ThreadsScraper,
  XTwitterScraper,
} from "./scrapers/index.js";

function withTimeout(promise, ms, label) {
  let timer = null;
  const timeoutPromise = new Promise((_, reject) => {
    timer = setTimeout(() => {
      reject(new Error(`Timeout (>${Math.round(ms / 1000)}s) on ${label}`));
    }, ms);
    if (typeof timer.unref === "function") timer.unref();
  });
  return Promise.race([promise, timeoutPromise]).finally(() => {
    if (timer) clearTimeout(timer);
  });
}

export async function runDiagnose() {
  const settings = loadSettings(".env");
  const extraPatterns = compileExtraPatterns(settings.extraReferralRegex || []);
  const geminiAgent = new GeminiAgent(settings);

  const scrapers = [
    new XTwitterScraper(settings),
    new ThreadsScraper(settings),
    new RedditScraper(settings),
    new BlueskyScraper(settings),
    new HackerNewsScraper(settings),
    new MastodonScraper(settings),
    new GitHubScraper(settings),
    new GeminiWebDiscoveryScraper(geminiAgent),
  ];

  console.log("\n=== Diagnostik Multi-Agent Claude Referral Bot (Node.js) ===");
  console.log("Query aktif:", settings.searchQueries);
  console.log(`Batas umur post: ${settings.maxPostAgeMinutes} menit`);
  const [, aiDesc] = geminiAgent.extractorStatusSummary();
  const [, webAiDesc] = geminiAgent.discoveryStatusSummary();
  console.log(`AI Extractor: ${aiDesc}`);
  console.log(`AI Web Discovery: ${webAiDesc}\n`);

  for (const scraper of scrapers) {
    const [ready, mode] = scraper.statusSummary();
    console.log(`--- ${platformLabel(scraper.platform)} ---`);
    console.log(`Mode: ${mode} (ready=${ready})`);
    if (!ready) continue;

    try {
      const posts = await withTimeout(
        scraper.fetchRecentPosts(),
        45_000,
        scraper.platform
      );
      const freshPosts = posts.filter((p) =>
        isPostFresh(p, settings.maxPostAgeHours, settings.maxPostAgeMinutes)
      );
      console.log(
        `Post diambil: ${posts.length} (Fresh <= ${settings.maxPostAgeMinutes}m: ${freshPosts.length})`
      );
      let matchCount = 0;
      for (let idx = 0; idx < Math.min(8, freshPosts.length); idx += 1) {
        const post = freshPosts[idx];
        let matches = extractMatchesFromPost(
          post,
          settings.referralStrictUrlOnly,
          extraPatterns
        );
        if (matches.length === 0) {
          matches = await geminiAgent.extractMatchesFromPost(
            post,
            settings.referralStrictUrlOnly,
            extraPatterns
          );
        }
        matchCount += matches.length;
        const preview = String(post.text || "")
          .replace(/\s+/g, " ")
          .trim()
          .slice(0, 100);
        const tsLabel = post.createdAt || "unknown";
        console.log(`  [${idx + 1}] ${post.author} | ${tsLabel} | ${post.postUrl}`);
        console.log(`      text: ${preview}`);
        if (post.candidateUrls && post.candidateUrls.length > 0) {
          console.log("      urls:", post.candidateUrls.slice(0, 3));
        }
        if (matches.length > 0) {
          console.log(
            "      MATCH:",
            matches.map((m) => m.referralUrl)
          );
        }
      }
      console.log(`Total referral match fresh dari batch ini: ${matchCount}\n`);
    } catch (err) {
      console.log(`ERROR: ${err?.message || err}\n`);
    } finally {
      await scraper.close();
    }
  }
}

const isEntrypoint =
  process.argv[1] &&
  import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href;

if (isEntrypoint) {
  runDiagnose().catch((err) => {
    console.error("Diagnostik gagal:", err);
    process.exit(1);
  });
}
