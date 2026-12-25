import {
  LinkStatus,
  linkStatusBadge,
  linkStatusLabel,
  platformBadge,
  platformLabel,
} from "./models.js";

export const BOT_MENU_COMMANDS = [
  { command: "menu", description: "☰ Tampilkan semua fitur & tombol cepat" },
  { command: "list", description: "📋 Daftar link aktif vs sudah dipakai" },
  { command: "scan", description: "🔍 Scan semua sumber & agent sekarang" },
  { command: "check", description: "🩺 Cek ulang status semua link" },
  { command: "status", description: "📊 Status bot, scraper & statistik" },
  { command: "recent", description: "🕒 Lihat 5 link referral terakhir" },
  { command: "pause", description: "⏸️ Jeda pemantauan otomatis" },
  { command: "resume", description: "▶️ Lanjutkan pemantauan otomatis" },
  { command: "start", description: "🤖 Mulai ulang & lihat ringkasan" },
];

export const REPLY_MENU_LAYOUT = [
  ["📋 Daftar Link", "🔍 Scan Sekarang"],
  ["🩺 Cek Status Link", "📊 Status Bot"],
  ["🕒 5 Terakhir", "☰ Semua Fitur"],
];

export function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

export function formatMatchHtml(match) {
  let platformLine = escapeHtml(platformLabel(match.platform));
  if (match.sourceContext) {
    platformLine += ` (${escapeHtml(match.sourceContext)})`;
  }

  const author = escapeHtml(match.author);
  const postUrlEsc = escapeHtml(match.postUrl);
  const refUrlEsc = escapeHtml(match.referralUrl);
  const snippetEsc = escapeHtml(match.snippet);

  let statusLine = `${linkStatusBadge(match.linkStatus)} <b>Status Link:</b> ${escapeHtml(
    linkStatusLabel(match.linkStatus)
  )}`;
  if (match.statusReason) {
    statusLine += `\nℹ️ <i>Info Cek:</i> ${escapeHtml(match.statusReason)}`;
  }
  const idTag = match.id !== null && match.id !== undefined ? ` <code>#${match.id}</code>` : "";

  const lines = [
    `${platformBadge(match.platform)} <b>Claude Referral Ditemukan!</b>${idTag}`,
    `📌 <b>Platform:</b> ${platformLine}`,
    `👤 <b>Author:</b> ${author}`,
    statusLine,
    "",
    "🔗 <b>Link Post:</b>",
    `<a href="${postUrlEsc}">${postUrlEsc}</a>`,
    "",
    "📋 <b>Link Referral (1-Klik Copy):</b>",
    `<code>${refUrlEsc}</code>`,
  ];

  if (snippetEsc) {
    lines.push("", `📝 <i>Cuplikan:</i>\n<blockquote>${snippetEsc}</blockquote>`);
  }
  return lines.join("\n");
}

export function formatStatusChangeHtml(match, oldStatus, newStatus) {
  const refEsc = escapeHtml(match.referralUrl);
  const postEsc = escapeHtml(match.postUrl);
  const idTag = match.id !== null && match.id !== undefined ? `#${match.id} ` : "";
  const lines = [
    `🔔 <b>Perubahan Status Link Referral ${idTag}</b>`,
    `${linkStatusBadge(oldStatus)} ${escapeHtml(linkStatusLabel(oldStatus))} ➡️ ${linkStatusBadge(
      newStatus
    )} <b>${escapeHtml(linkStatusLabel(newStatus))}</b>`,
  ];
  if (match.statusReason) {
    lines.push(`ℹ️ <i>Alasan:</i> ${escapeHtml(match.statusReason)}`);
  }
  lines.push(
    "",
    `📋 <code>${refEsc}</code>`,
    `🔗 <a href="${postEsc}">Buka Postingan (${escapeHtml(platformLabel(match.platform))})</a>`
  );
  return lines.join("\n");
}

export function formatLinksListPages(
  matches,
  stats,
  statusFilter = null,
  maxChars = 3600
) {
  const header =
    "📋 <b>Daftar Link Referral Claude</b>\n" +
    `🟢 Belum Dipakai: <b>${stats.available || 0}</b> | ` +
    `🔴 Sudah Dipakai: <b>${stats.used || 0}</b> | ` +
    `🟡 Cek Manual: <b>${stats.unknown || 0}</b>\n`;

  let sections = [
    [LinkStatus.AVAILABLE, "🟢 <b>BELUM DIPAKAI (AKTIF)</b>"],
    [LinkStatus.USED, "🔴 <b>SUDAH DIPAKAI / EXPIRED</b>"],
    [LinkStatus.UNKNOWN, "🟡 <b>PERLU CEK MANUAL</b>"],
  ];
  if (statusFilter) {
    sections = sections.filter(([s]) => s === statusFilter);
  }

  const linesAll = [header];
  let hasAny = false;

  for (const [secStatus, secTitle] of sections) {
    const group = matches.filter((m) => m.linkStatus === secStatus);
    if (group.length === 0 && !statusFilter) continue;
    hasAny = true;
    linesAll.push(`\n${secTitle} (${group.length})`);
    if (group.length === 0) {
      linesAll.push("<i>Tidak ada data.</i>");
      continue;
    }
    group.forEach((m, idx) => {
      const num = idx + 1;
      const idStr = m.id !== null && m.id !== undefined ? `#${m.id}` : `#${num}`;
      const refEsc = escapeHtml(m.referralUrl);
      const postEsc = escapeHtml(m.postUrl);
      const reasonStr = m.statusReason
        ? ` — <i>${escapeHtml(m.statusReason)}</i>`
        : "";
      linesAll.push(
        `${num}. <b>${idStr}</b> ${platformBadge(m.platform)} ` +
          `<a href="${postEsc}">Post</a>${reasonStr}\n` +
          `   <code>${refEsc}</code>`
      );
    });
  }

  if (!hasAny) {
    linesAll.push("\n📭 <i>Belum ada link referral yang tersimpan.</i>");
  }

  const pages = [];
  let current = "";
  for (const line of linesAll) {
    const candidate = current ? `${current}\n${line}` : line;
    if (candidate.length > maxChars && current) {
      pages.push(current);
      current = line;
    } else {
      current = candidate;
    }
  }
  if (current) pages.push(current);
  return pages;
}

export function buildMatchReplyMarkup(match) {
  const inlineKeyboard = [];
  if (match.referralUrl && match.referralUrl.length >= 1 && match.referralUrl.length <= 256) {
    inlineKeyboard.push([
      {
        text: "📋 Copy Link Referral (1-Klik)",
        copy_text: { text: match.referralUrl },
      },
    ]);
  }
  inlineKeyboard.push([
    { text: "🔗 Buka Postingan", url: match.postUrl },
    { text: "🚀 Buka Link Referral", url: match.referralUrl },
  ]);
  if (match.id !== null && match.id !== undefined) {
    const toggleBtn =
      match.linkStatus === LinkStatus.USED
        ? { text: "✅ Tandai Belum Dipakai", callback_data: `mark_avail:${match.id}` }
        : { text: "❌ Tandai Sudah Dipakai", callback_data: `mark_used:${match.id}` };
    inlineKeyboard.push([
      { text: "🔄 Cek Status", callback_data: `recheck:${match.id}` },
      toggleBtn,
    ]);
  }
  return { inline_keyboard: inlineKeyboard };
}

export function buildListReplyMarkup() {
  return {
    inline_keyboard: [
      [
        { text: "📋 Semua", callback_data: "list:all" },
        { text: "🟢 Belum Dipakai", callback_data: "list:available" },
        { text: "🔴 Sudah Dipakai", callback_data: "list:used" },
      ],
      [
        { text: "🟡 Cek Manual", callback_data: "list:unknown" },
        { text: "🔄 Cek Ulang Semua", callback_data: "recheck_all" },
      ],
    ],
  };
}

export function formatMenuHtml(paused, intervalSeconds, stats) {
  const stateLabel = paused
    ? "⏸️ Dijeda"
    : `🟢 Aktif (tiap ${intervalSeconds} detik)`;
  return [
    "☰ <b>Menu Semua Fitur Bot</b>",
    `⚙️ <b>Status:</b> ${stateLabel}`,
    `📦 <b>Ringkasan Link:</b> 🟢 Aktif: <b>${stats.available || 0}</b> | ` +
      `🔴 Dipakai: <b>${stats.used || 0}</b> | ` +
      `🟡 Cek Manual: <b>${stats.unknown || 0}</b>`,
    "",
    "Pilih fitur lewat tombol di bawah ini atau ikon <b>≡ Menu (Garis 3)</b> di sebelah kolom ketik pesan:",
  ].join("\n");
}

export function buildMenuReplyMarkup(paused) {
  const pauseBtn = paused
    ? { text: "▶️ Lanjutkan Bot", callback_data: "menu_act:toggle_pause" }
    : { text: "⏸️ Jeda Bot", callback_data: "menu_act:toggle_pause" };
  return {
    inline_keyboard: [
      [
        { text: "📋 Daftar Semua Link", callback_data: "menu_act:list" },
        { text: "🟢 Hanya Link Aktif", callback_data: "menu_act:list_avail" },
      ],
      [
        { text: "🔍 Scan Sekarang", callback_data: "menu_act:scan" },
        { text: "🩺 Cek Semua Link", callback_data: "menu_act:check" },
      ],
      [
        { text: "📊 Status Scraper", callback_data: "menu_act:status" },
        { text: "🕒 5 Terakhir", callback_data: "menu_act:recent" },
      ],
      [pauseBtn],
    ],
  };
}

export function buildQuickReplyKeyboard() {
  return {
    keyboard: REPLY_MENU_LAYOUT.map((row) => row.map((text) => ({ text }))),
    resize_keyboard: true,
    is_persistent: true,
    input_field_placeholder: "Pilih fitur atau ketik perintah...",
  };
}
