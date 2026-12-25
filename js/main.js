import path from "node:path";
import { pathToFileURL } from "node:url";
import { loadSettings } from "./config.js";
import { runDiagnose } from "./diagnose.js";
import { GeminiAgent, GeminiWebDiscoveryScraper } from "./gemini_agent.js";
import { ReferralMonitor } from "./monitor.js";
import {
  BlueskyScraper,
  GitHubScraper,
  HackerNewsScraper,
  MastodonScraper,
  RedditScraper,
  ThreadsScraper,
  XTwitterScraper,
} from "./scrapers/index.js";
import { ReferralStorage } from "./storage.js";
import { TelegramApp } from "./telegram_bot.js";

async function main() {
  if (process.argv.includes("--diagnose")) {
    await runDiagnose();
    return;
  }

  const settings = loadSettings(".env");
  if (!settings.telegramBotToken) {
    console.error(
      "❌ TELEGRAM_BOT_TOKEN belum diisi di .env! Isi token bot Telegram terlebih dahulu."
    );
    process.exit(1);
  }

  const storage = new ReferralStorage(settings.storePath);
  await storage.init();

  if (settings.telegramChatId) {
    const n = Number(settings.telegramChatId);
    if (Number.isSafeInteger(n)) {
      await storage.addSubscriber(n);
    }
  }

  const geminiAgent = new GeminiAgent(settings);
  const scrapers = [
    new RedditScraper(settings),
    new XTwitterScraper(settings),
    new ThreadsScraper(settings),
    new BlueskyScraper(settings),
    new HackerNewsScraper(settings),
    new MastodonScraper(settings),
    new GitHubScraper(settings),
    new GeminiWebDiscoveryScraper(geminiAgent),
  ];

  const app = new TelegramApp({ settings, storage, scrapers });
  const monitor = new ReferralMonitor({
    settings,
    storage,
    scrapers,
    geminiAgent,
    onMatch: (m) => app.sendMatchNotification(m),
    onStatusChange: (m, oldS, newS) =>
      app.sendStatusChangeNotification(m, oldS, newS),
  });
  app.attachMonitor(monitor);

  const [aiReady, aiMode] = geminiAgent.extractorStatusSummary();
  console.info(
    `🚀 Claude Referral Multi-Agent Bot (Node.js) aktif! Scan tiap ${settings.pollIntervalSeconds}s | Gemini AI Extractor: ${aiMode} (ready=${aiReady})`
  );

  let shuttingDown = false;
  const shutdown = async (signal) => {
    if (shuttingDown) return;
    shuttingDown = true;
    console.info(`[main] Menerima sinyal ${signal}, menghentikan bot...`);
    await app.close();
    await monitor.stop();
    process.exit(0);
  };

  process.once("SIGINT", () => shutdown("SIGINT"));
  process.once("SIGTERM", () => shutdown("SIGTERM"));

  monitor.start();
  try {
    await app.startPolling();
  } finally {
    await monitor.stop();
    await app.close();
  }
}

const isEntrypoint =
  process.argv[1] &&
  import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href;

if (isEntrypoint) {
  main().catch((err) => {
    console.error("[main] Fatal error:", err);
    process.exit(1);
  });
}
