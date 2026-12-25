import { Bot } from "grammy";
import {
  BOT_MENU_COMMANDS,
  buildListReplyMarkup,
  buildMatchReplyMarkup,
  buildMenuReplyMarkup,
  buildQuickReplyKeyboard,
  escapeHtml,
  formatLinksListPages,
  formatMatchHtml,
  formatMenuHtml,
  formatStatusChangeHtml,
} from "./formatter.js";
import { LinkStatus, platformLabel } from "./models.js";

const LINK_PREVIEW_DISABLED = { is_disabled: true };

export class TelegramApp {
  constructor({ settings, storage, scrapers }) {
    this.settings = settings;
    this.storage = storage;
    this.scrapers = scrapers;
    this.bot = new Bot(settings.telegramBotToken);
    this.monitor = null;
    this._registerHandlers();
  }

  attachMonitor(monitor) {
    this.monitor = monitor;
  }

  _isAuthorizedChat(chatId) {
    const allowed = this.settings.telegramAllowedChatIds;
    if (!allowed || allowed.size === 0) return true;
    if (chatId === undefined || chatId === null) return false;
    return allowed.has(Number(chatId));
  }

  async setupMenuButton() {
    for (let attempt = 1; attempt <= 2; attempt += 1) {
      try {
        await this.bot.api.setMyCommands(BOT_MENU_COMMANDS);
        await this.bot.api.setChatMenuButton({
          menu_button: { type: "commands" },
        });
        return;
      } catch (err) {
        if (attempt === 2) {
          console.warn(
            `[telegram] Gagal memasang tombol menu (Garis 3): ${err?.message || err}`
          );
        } else {
          await new Promise((r) => setTimeout(r, 2000));
        }
      }
    }
  }

  async _sendMenuPanel(targetIdOrCtx, isCtx = true) {
    const paused = await this.storage.isPaused();
    const stats = await this.storage.getStats();
    const html = formatMenuHtml(
      paused,
      this.settings.pollIntervalSeconds,
      stats
    );
    const markup = buildMenuReplyMarkup(paused);
    if (isCtx) {
      await targetIdOrCtx.reply(html, {
        parse_mode: "HTML",
        reply_markup: markup,
        link_preview_options: LINK_PREVIEW_DISABLED,
      });
    } else {
      await this.bot.api.sendMessage(targetIdOrCtx, html, {
        parse_mode: "HTML",
        reply_markup: markup,
        link_preview_options: LINK_PREVIEW_DISABLED,
      });
    }
  }

  async _buildStatusHtml() {
    const paused = await this.storage.isPaused();
    const stats = await this.storage.getStats();
    const state = paused
      ? "⏸️ Dijeda"
      : `🟢 Aktif (tiap ${this.settings.pollIntervalSeconds} detik)`;
    const checkState = this.settings.autoCheckLinks
      ? `Aktif (re-check tiap ${this.settings.recheckIntervalSeconds}s)`
      : "Nonaktif";

    const lines = [
      `📊 <b>Status Bot:</b> ${state}`,
      `🩺 <b>Auto-Cek Link:</b> ${escapeHtml(checkState)}`,
    ];
    if (this.monitor?.lastScanAt) {
      lines.push(
        `🕒 <b>Scan terakhir:</b> ${this.monitor.lastScanAt
          .toISOString()
          .replace("T", " ")
          .slice(0, 19)} UTC`
      );
    }
    lines.push(
      "",
      `📦 <b>Statistik Link (${stats.total} total):</b>`,
      `• 🟢 Belum Dipakai (Aktif): <b>${stats.available}</b>`,
      `• 🔴 Sudah Dipakai / Expired: <b>${stats.used}</b>`,
      `• 🟡 Perlu Cek Manual / Cloudflare: <b>${stats.unknown}</b>`,
      `• Platform: X=${stats.x || 0} | Threads=${stats.threads || 0} | Reddit=${stats.reddit || 0} | Bluesky=${stats.bluesky || 0} | HN=${stats.hackernews || 0} | Mastodon=${stats.mastodon || 0} | GitHub=${stats.github || 0} | Web=${stats.web || 0}`,
      "",
      "<b>Sumber Scraper / Agent:</b>"
    );

    if (this.monitor?.geminiAgent) {
      const [aiReady, aiDesc] = this.monitor.geminiAgent.extractorStatusSummary();
      lines.push(
        `${aiReady ? "🤖" : "⚪"} <b>Gemini AI Extractor:</b> ${escapeHtml(aiDesc)}`
      );
    }

    for (const s of this.scrapers) {
      const [ready, desc] = s.statusSummary();
      const icon = ready ? "✅" : "⚠️";
      lines.push(`${icon} <b>${escapeHtml(platformLabel(s.platform))}:</b> ${escapeHtml(desc)}`);
      const last = this.monitor?.lastResults?.[s.platform];
      if (last) {
        if (last.error) {
          lines.push(`   ↳ Last error: <code>${escapeHtml(last.error.slice(0, 120))}</code>`);
        } else if (last.skippedReason) {
          lines.push(`   ↳ Skipped: ${escapeHtml(last.skippedReason)}`);
        } else {
          lines.push(
            `   ↳ Last scan: ${last.postsScanned} post dicek, ${last.matchesFound} match baru`
          );
        }
      }
    }
    return lines.join("\n");
  }

  async _sendLinksList(replyFn, statusFilter = null) {
    const stats = await this.storage.getStats();
    const matches = await this.storage.listMatchesByStatus(statusFilter, 40);
    const pages = formatLinksListPages(matches, stats, statusFilter);
    const markup = buildListReplyMarkup();
    for (let idx = 0; idx < pages.length; idx += 1) {
      await replyFn(pages[idx], {
        parse_mode: "HTML",
        link_preview_options: LINK_PREVIEW_DISABLED,
        reply_markup: idx === pages.length - 1 ? markup : undefined,
      });
    }
  }

  _registerHandlers() {
    this.bot.catch((err) => {
      console.error("[telegram] Error while handling update:", err?.error || err);
    });

    const guard = async (ctx) => {
      if (!this._isAuthorizedChat(ctx.chat?.id)) {
        if (ctx.callbackQuery) {
          await ctx.answerCallbackQuery({
            text: "Akses ditolak.",
            show_alert: true,
          });
        } else {
          await ctx.reply("⛔ Akses ditolak untuk chat ID ini.");
        }
        return false;
      }
      return true;
    };

    this.bot.command("start", async (ctx) => {
      if (!(await guard(ctx))) return;
      if (ctx.chat?.id !== undefined) {
        await this.storage.addSubscriber(ctx.chat.id);
      }
      const lines = [
        "🤖 <b>Claude Referral Scraper Bot Aktif!</b>",
        `⏱ Interval scan: setiap <b>${this.settings.pollIntervalSeconds} detik</b>`,
        `🩺 Auto cek link aktif: <b>${this.settings.autoCheckLinks ? "Ya" : "Tidak"}</b>`,
        `🆔 Chat ID terdaftar: <code>${ctx.chat?.id}</code>`,
        "",
        "<b>Status Sumber Media Sosial:</b>",
      ];
      for (const s of this.scrapers) {
        const [ready, desc] = s.statusSummary();
        lines.push(`${ready ? "✅" : "⚠️"} <b>${escapeHtml(platformLabel(s.platform))}:</b> ${escapeHtml(desc)}`);
      }
      lines.push(
        "",
        "<b>Gunakan tombol cepat di bawah atau tekan tombol ≡ Menu (Garis 3) untuk semua fitur:</b>",
        "/menu — Tampilkan panel semua fitur",
        "/list — List link yang belum dipakai vs sudah dipakai",
        "/check — Cek ulang status semua link aktif/manual",
        "/status — Cek status scraper & statistik",
        "/scan — Jalankan pencarian manual sekarang",
        "/recent — Lihat 5 link referral terakhir",
        "/used &lt;id&gt; — Tandai link #id sudah dipakai",
        "/avail &lt;id&gt; — Tandai link #id belum dipakai",
        "/pause — Jeda pemantauan otomatis",
        "/resume — Lanjutkan pemantauan otomatis"
      );
      await ctx.reply(lines.join("\n"), {
        parse_mode: "HTML",
        reply_markup: buildQuickReplyKeyboard(),
        link_preview_options: LINK_PREVIEW_DISABLED,
      });
      await this._sendMenuPanel(ctx, true);
    });

    this.bot.command("menu", async (ctx) => {
      if (!(await guard(ctx))) return;
      await this._sendMenuPanel(ctx, true);
    });

    this.bot.command("status", async (ctx) => {
      if (!(await guard(ctx))) return;
      await ctx.reply(await this._buildStatusHtml(), {
        parse_mode: "HTML",
        link_preview_options: LINK_PREVIEW_DISABLED,
      });
    });

    this.bot.command("list", async (ctx) => {
      if (!(await guard(ctx))) return;
      const arg = String(ctx.match || "").trim().toLowerCase();
      let statusFilter = null;
      if (["avail", "available", "aktif", "belum"].includes(arg)) {
        statusFilter = LinkStatus.AVAILABLE;
      } else if (["used", "dipakai", "expired", "habis"].includes(arg)) {
        statusFilter = LinkStatus.USED;
      } else if (["unknown", "manual"].includes(arg)) {
        statusFilter = LinkStatus.UNKNOWN;
      }
      await this._sendLinksList((txt, opts) => ctx.reply(txt, opts), statusFilter);
    });

    const handleCheck = async (ctx) => {
      if (!(await guard(ctx))) return;
      if (!this.monitor) {
        await ctx.reply("⚠️ Monitor belum terhubung.");
        return;
      }
      const statusMsg = await ctx.reply(
        "🩺 Sedang mengecek status link aktif & manual..."
      );
      const changes = await this.monitor.recheckLinks(15, 0, false);
      const stats = await this.storage.getStats();
      const summaryLines = [
        `✅ <b>Pengecekan selesai!</b> Perubahan status terdeteksi: <b>${changes.length}</b>`,
        `🟢 Aktif: <b>${stats.available}</b> | 🔴 Dipakai: <b>${stats.used}</b> | 🟡 Cek Manual: <b>${stats.unknown}</b>`,
      ];
      for (const [m, oldS, newS] of changes.slice(0, 10)) {
        summaryLines.push(
          `• <code>#${m.id}</code> ${escapeHtml(oldS)} ➡️ <b>${escapeHtml(newS)}</b> (<code>${escapeHtml(m.referralUrl)}</code>)`
        );
      }
      try {
        await this.bot.api.editMessageText(
          ctx.chat.id,
          statusMsg.message_id,
          summaryLines.join("\n"),
          {
            parse_mode: "HTML",
            link_preview_options: LINK_PREVIEW_DISABLED,
            reply_markup: buildListReplyMarkup(),
          }
        );
      } catch {
        await ctx.reply(summaryLines.join("\n"), {
          parse_mode: "HTML",
          link_preview_options: LINK_PREVIEW_DISABLED,
          reply_markup: buildListReplyMarkup(),
        });
      }
    };

    const handleMarkStatus = async (ctx, targetStatus, rawIdArg) => {
      if (!(await guard(ctx))) return;
      const cleaned = String(rawIdArg || "").trim().replace(/^#/, "");
      const matchId = Number.parseInt(cleaned, 10);
      if (!Number.isSafeInteger(matchId)) {
        const cmdName = targetStatus === LinkStatus.USED ? "/used" : "/avail";
        await ctx.reply(
          `Format: <code>${cmdName} &lt;id&gt;</code> (contoh: <code>${cmdName} 3</code>)`,
          { parse_mode: "HTML" }
        );
        return;
      }
      const reason =
        targetStatus === LinkStatus.USED
          ? "Ditandai sudah dipakai secara manual"
          : "Ditandai belum dipakai secara manual";
      const updated = await this.storage.updateLinkStatus(
        matchId,
        targetStatus,
        reason
      );
      if (!updated) {
        await ctx.reply(
          `❌ Link dengan ID <code>#${matchId}</code> tidak ditemukan.`,
          { parse_mode: "HTML" }
        );
        return;
      }
      const badge =
        targetStatus === LinkStatus.USED ? "🔴 Sudah Dipakai" : "🟢 Belum Dipakai";
      await ctx.reply(
        `✅ Link <code>#${matchId}</code> ditandai <b>${badge}</b>:\n<code>${escapeHtml(updated.referralUrl)}</code>`,
        { parse_mode: "HTML" }
      );
    };

    this.bot.command("check", handleCheck);
    this.bot.command("used", (ctx) =>
      handleMarkStatus(ctx, LinkStatus.USED, ctx.match)
    );
    this.bot.command("avail", (ctx) =>
      handleMarkStatus(ctx, LinkStatus.AVAILABLE, ctx.match)
    );

    const handleScan = async (ctx) => {
      if (!(await guard(ctx))) return;
      if (!this.monitor) {
        await ctx.reply("⚠️ Monitor belum terhubung.");
        return;
      }
      const statusMsg = await ctx.reply(
        "🔎 Sedang melakukan scan ke semua sumber (X, Threads, Reddit, Bluesky, HN, Mastodon, GitHub, Web AI)..."
      );
      const [newMatches, results] = await this.monitor.scanOnce();
      const summaryLines = [
        `✅ <b>Scan selesai!</b> Ditemukan <b>${newMatches.length}</b> link referral baru.`,
      ];
      for (const r of results) {
        const label = escapeHtml(platformLabel(r.platform));
        if (r.error) {
          summaryLines.push(`• ${label}: ❌ ${escapeHtml(r.error.slice(0, 100))}`);
        } else if (r.skippedReason) {
          summaryLines.push(`• ${label}: ⚠️ ${escapeHtml(r.skippedReason)}`);
        } else {
          summaryLines.push(
            `• ${label}: ${r.postsScanned} post dicek, ${r.matchesFound} match baru`
          );
        }
      }
      try {
        await this.bot.api.editMessageText(
          ctx.chat.id,
          statusMsg.message_id,
          summaryLines.join("\n"),
          { parse_mode: "HTML" }
        );
      } catch {
        await ctx.reply(summaryLines.join("\n"), { parse_mode: "HTML" });
      }
    };

    this.bot.command("scan", handleScan);

    this.bot.command("pause", async (ctx) => {
      if (!(await guard(ctx))) return;
      await this.storage.setPaused(true);
      await ctx.reply(
        "⏸️ Pemantauan otomatis dijeda. Ketik /resume untuk melanjutkan."
      );
    });

    this.bot.command("resume", async (ctx) => {
      if (!(await guard(ctx))) return;
      await this.storage.setPaused(false);
      await ctx.reply(
        `▶️ Pemantauan otomatis dilanjutkan (interval ${this.settings.pollIntervalSeconds} detik).`
      );
    });

    const handleRecent = async (ctx) => {
      if (!(await guard(ctx))) return;
      const items = await this.storage.recentMatches(5);
      if (items.length === 0) {
        await ctx.reply("📭 Belum ada link referral yang tersimpan.");
        return;
      }
      for (const m of items) {
        await ctx.reply(formatMatchHtml(m), {
          parse_mode: "HTML",
          link_preview_options: LINK_PREVIEW_DISABLED,
          reply_markup: buildMatchReplyMarkup(m),
        });
      }
    };

    this.bot.command("recent", handleRecent);

    // Persistent ReplyKeyboard shortcuts
    this.bot.on("message:text", async (ctx, next) => {
      const txt = String(ctx.message?.text || "").trim();
      if (txt === "☰ Semua Fitur") {
        if (!(await guard(ctx))) return;
        await this._sendMenuPanel(ctx, true);
        return;
      }
      if (txt === "📋 Daftar Link") {
        if (!(await guard(ctx))) return;
        await this._sendLinksList((t, opts) => ctx.reply(t, opts), null);
        return;
      }
      if (txt === "🔍 Scan Sekarang") {
        await handleScan(ctx);
        return;
      }
      if (txt === "🩺 Cek Status Link") {
        await handleCheck(ctx);
        return;
      }
      if (txt === "📊 Status Bot") {
        if (!(await guard(ctx))) return;
        await ctx.reply(await this._buildStatusHtml(), {
          parse_mode: "HTML",
          link_preview_options: LINK_PREVIEW_DISABLED,
        });
        return;
      }
      if (txt === "🕒 5 Terakhir") {
        await handleRecent(ctx);
        return;
      }
      await next();
    });

    // Inline keyboard callbacks
    this.bot.on("callback_query:data", async (ctx) => {
      if (!(await guard(ctx))) return;
      const data = ctx.callbackQuery.data || "";

      if (data.startsWith("recheck:")) {
        if (!this.monitor) {
          await ctx.answerCallbackQuery({
            text: "Monitor tidak tersedia",
            show_alert: true,
          });
          return;
        }
        const matchId = Number.parseInt(data.split(":", 2)[1], 10);
        const match = await this.storage.getMatchById(matchId);
        if (!match) {
          await ctx.answerCallbackQuery({
            text: "Link tidak ditemukan di database",
            show_alert: true,
          });
          return;
        }
        await ctx.answerCallbackQuery({ text: "⏳ Mengecek status link ke Claude..." });
        const updated = await this.monitor.checkSingleMatch(match);
        try {
          await ctx.editMessageText(formatMatchHtml(updated), {
            parse_mode: "HTML",
            link_preview_options: LINK_PREVIEW_DISABLED,
            reply_markup: buildMatchReplyMarkup(updated),
          });
        } catch {
          // Ignore Telegram "message is not modified"
        }
        return;
      }

      if (data.startsWith("mark_used:") || data.startsWith("mark_avail:")) {
        const [action, rawId] = data.split(":", 2);
        const matchId = Number.parseInt(rawId, 10);
        const newStatus =
          action === "mark_used" ? LinkStatus.USED : LinkStatus.AVAILABLE;
        const reason =
          newStatus === LinkStatus.USED
            ? "Ditandai sudah dipakai lewat tombol"
            : "Ditandai belum dipakai lewat tombol";
        const updated = await this.storage.updateLinkStatus(
          matchId,
          newStatus,
          reason
        );
        if (!updated) {
          await ctx.answerCallbackQuery({
            text: "Link tidak ditemukan di database",
            show_alert: true,
          });
          return;
        }
        await ctx.answerCallbackQuery({
          text:
            newStatus === LinkStatus.USED
              ? "Ditandai: Sudah Dipakai"
              : "Ditandai: Belum Dipakai",
        });
        try {
          await ctx.editMessageText(formatMatchHtml(updated), {
            parse_mode: "HTML",
            link_preview_options: LINK_PREVIEW_DISABLED,
            reply_markup: buildMatchReplyMarkup(updated),
          });
        } catch {
          // Ignore not modified
        }
        return;
      }

      if (data.startsWith("list:")) {
        const rawFilter = data.split(":", 2)[1];
        let statusFilter = null;
        if (rawFilter === "available") statusFilter = LinkStatus.AVAILABLE;
        else if (rawFilter === "used") statusFilter = LinkStatus.USED;
        else if (rawFilter === "unknown") statusFilter = LinkStatus.UNKNOWN;

        const stats = await this.storage.getStats();
        const matches = await this.storage.listMatchesByStatus(statusFilter, 40);
        const pages = formatLinksListPages(matches, stats, statusFilter);
        await ctx.answerCallbackQuery();
        try {
          await ctx.editMessageText(pages[0], {
            parse_mode: "HTML",
            link_preview_options: LINK_PREVIEW_DISABLED,
            reply_markup: buildListReplyMarkup(),
          });
        } catch {
          // Ignore not modified
        }
        return;
      }

      if (data === "recheck_all") {
        if (!this.monitor) {
          await ctx.answerCallbackQuery({
            text: "Monitor tidak tersedia",
            show_alert: true,
          });
          return;
        }
        await ctx.answerCallbackQuery({ text: "⏳ Mengecek ulang semua link..." });
        await this.monitor.recheckLinks(15, 0, false);
        const stats = await this.storage.getStats();
        const matches = await this.storage.listMatchesByStatus(null, 40);
        const pages = formatLinksListPages(matches, stats, null);
        try {
          await ctx.editMessageText(pages[0], {
            parse_mode: "HTML",
            link_preview_options: LINK_PREVIEW_DISABLED,
            reply_markup: buildListReplyMarkup(),
          });
        } catch {
          // Ignore not modified
        }
        return;
      }

      if (data.startsWith("menu_act:")) {
        const act = data.split(":", 2)[1];
        if (act === "list") {
          await ctx.answerCallbackQuery();
          await this._sendLinksList((t, opts) => ctx.reply(t, opts), null);
        } else if (act === "list_avail") {
          await ctx.answerCallbackQuery();
          await this._sendLinksList(
            (t, opts) => ctx.reply(t, opts),
            LinkStatus.AVAILABLE
          );
        } else if (act === "scan") {
          await ctx.answerCallbackQuery({ text: "⏳ Memulai scan..." });
          if (this.monitor) {
            const [newMatches] = await this.monitor.scanOnce();
            await ctx.reply(
              `✅ Scan selesai! Ditemukan <b>${newMatches.length}</b> link referral baru.`,
              { parse_mode: "HTML" }
            );
          }
        } else if (act === "check") {
          await ctx.answerCallbackQuery({ text: "⏳ Mengecek status semua link..." });
          if (this.monitor) {
            const changes = await this.monitor.recheckLinks(15, 0, false);
            const stats = await this.storage.getStats();
            await ctx.reply(
              `✅ Cek selesai! Perubahan: <b>${changes.length}</b>\n🟢 Aktif: <b>${stats.available}</b> | 🔴 Dipakai: <b>${stats.used}</b> | 🟡 Manual: <b>${stats.unknown}</b>`,
              { parse_mode: "HTML" }
            );
          }
        } else if (act === "status") {
          await ctx.answerCallbackQuery();
          await ctx.reply(await this._buildStatusHtml(), {
            parse_mode: "HTML",
            link_preview_options: LINK_PREVIEW_DISABLED,
          });
        } else if (act === "recent") {
          await ctx.answerCallbackQuery();
          await handleRecent(ctx);
        } else if (act === "toggle_pause") {
          const paused = !(await this.storage.isPaused());
          await this.storage.setPaused(paused);
          await ctx.answerCallbackQuery({
            text: paused ? "⏸️ Bot dijeda" : "▶️ Bot dilanjutkan",
          });
          const stats = await this.storage.getStats();
          try {
            await ctx.editMessageText(
              formatMenuHtml(paused, this.settings.pollIntervalSeconds, stats),
              {
                parse_mode: "HTML",
                link_preview_options: LINK_PREVIEW_DISABLED,
                reply_markup: buildMenuReplyMarkup(paused),
              }
            );
          } catch {
            // Ignore not modified
          }
        }
        return;
      }

      await ctx.answerCallbackQuery();
    });
  }

  async _targetChatIds() {
    const subs = await this.storage.listSubscribers();
    if (subs.length > 0) return subs;
    if (this.settings.telegramChatId) {
      const n = Number(this.settings.telegramChatId);
      if (Number.isSafeInteger(n)) return [n];
    }
    return [];
  }

  async sendMatchNotification(match) {
    const targets = await this._targetChatIds();
    if (targets.length === 0) {
      console.warn(
        `[telegram] No Telegram chat subscriber configured; skipping notification for ${match.referralUrl}`
      );
      return;
    }
    const text = formatMatchHtml(match);
    const replyMarkup = buildMatchReplyMarkup(match);
    for (const chatId of targets) {
      try {
        await this.bot.api.sendMessage(chatId, text, {
          parse_mode: "HTML",
          link_preview_options: LINK_PREVIEW_DISABLED,
          reply_markup: replyMarkup,
        });
      } catch (err) {
        console.error(
          `[telegram] Failed sending notification to chat_id=${chatId}:`,
          err
        );
      }
    }
  }

  async sendStatusChangeNotification(match, oldStatus, newStatus) {
    const targets = await this._targetChatIds();
    if (targets.length === 0) return;
    const text = formatStatusChangeHtml(match, oldStatus, newStatus);
    const replyMarkup = buildMatchReplyMarkup(match);
    for (const chatId of targets) {
      try {
        await this.bot.api.sendMessage(chatId, text, {
          parse_mode: "HTML",
          link_preview_options: LINK_PREVIEW_DISABLED,
          reply_markup: replyMarkup,
        });
      } catch (err) {
        console.error(
          `[telegram] Failed sending status change notification to chat_id=${chatId}:`,
          err
        );
      }
    }
  }

  async startPolling() {
    await this.setupMenuButton();
    await this.bot.start({
      drop_pending_updates: true,
      onStart: (botInfo) => {
        console.info(
          `[telegram] Run polling for bot @${botInfo.username} id=${botInfo.id}`
        );
      },
    });
  }

  async close() {
    try {
      await this.bot.stop();
    } catch {
      // ignore if already stopped
    }
  }
}
