import { loadSettings } from "./config.js";
import { GeminiAgent } from "./gemini_agent.js";

async function main() {
  const settings = loadSettings(".env");
  const agent = new GeminiAgent(settings);

  const [extractReady, extractDesc] = agent.extractorStatusSummary();
  const [webReady, webDesc] = agent.discoveryStatusSummary();
  console.log(`AI Extractor     : ${extractReady ? "✅" : "⚪"} ${extractDesc}`);
  console.log(`AI Web Discovery : ${webReady ? "✅" : "⚪"} ${webDesc}`);

  if (settings.bozrouterApiKey) {
    console.log(`\nMenguji koneksi BozRouter (${settings.bozrouterBaseUrl})...`);
    try {
      const { models, reply, model } = await agent.probeBozRouter();
      console.log(`✅ /models OK — ${models.length} model tersedia`);
      if (models.includes(model)) {
        console.log(`✅ Model aktif ditemukan: ${model}`);
      } else {
        console.warn(
          `⚠️ Model '${model}' tidak ada di daftar. Contoh model: ${models.slice(0, 8).join(", ")}`
        );
      }
      console.log(reply ? `✅ Chat OK: ${reply}` : "⚠️ Chat mengembalikan respons kosong");
    } catch (err) {
      console.error(`❌ Gagal: ${err?.message || err}`);
      process.exitCode = 1;
    }
  } else if (!settings.geminiApiKey) {
    console.log(
      "\n⚠️ Belum ada BOZROUTER_API_KEY atau GEMINI_API_KEY di .env — fitur AI belum aktif."
    );
    process.exitCode = 1;
  } else {
    console.log("\nGemini API key terdeteksi. Test koneksi hanya otomatis untuk BozRouter.");
  }
}

main().catch((err) => {
  console.error("AI check gagal:", err);
  process.exit(1);
});
