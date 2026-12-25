import path from "node:path";
import { pathToFileURL } from "node:url";
import { loadSettings } from "./config.js";
import {
  compileExtraPatterns,
  extractMatchesFromPost,
  isPostFresh,
} from "./extractor.js";
import { platformLabel } from "./models.js";
import {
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

  const scrapers = [
    new XTwitterScraper(settings),
    new ThreadsScraper(settings),
    new RedditScraper(settings),
  ];

  console.log("\n=== Diagnostik Scraper Claude Referral Bot (Node.js) ===");
  console.log("Query aktif:", settings.searchQueries);
  console.log(`Batas umur post: ${settings.maxPostAgeMinutes} menit\n`);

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
        const matches = extractMatchesFromPost(
          post,
          settings.referralStrictUrlOnly,
          extraPatterns
        );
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
