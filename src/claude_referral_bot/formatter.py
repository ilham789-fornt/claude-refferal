from __future__ import annotations

import html
from typing import Any

from .models import LinkStatus, ReferralMatch

BOT_MENU_COMMANDS: list[tuple[str, str]] = [
    ("menu", "☰ Tampilkan semua fitur & tombol cepat"),
    ("list", "📋 Daftar link aktif vs sudah dipakai"),
    ("scan", "🔍 Scan semua sumber & agent sekarang"),
    ("check", "🩺 Cek ulang status semua link"),
    ("status", "📊 Status bot, scraper & statistik"),
    ("recent", "🕒 Lihat 5 link referral terakhir"),
    ("pause", "⏸️ Jeda pemantauan otomatis"),
    ("resume", "▶️ Lanjutkan pemantauan otomatis"),
    ("start", "🤖 Mulai ulang & lihat ringkasan"),
]

REPLY_MENU_LAYOUT: list[list[str]] = [
    ["📋 Daftar Link", "🔍 Scan Sekarang"],
    ["🩺 Cek Status Link", "📊 Status Bot"],
    ["🕒 5 Terakhir", "☰ Semua Fitur"],
]


def format_match_html(match: ReferralMatch) -> str:
    """Format a referral discovery into Telegram HTML with link status, Link Post, and copyable Referral Link."""
    platform_line = html.escape(match.platform.label)
    if match.source_context:
        platform_line += f" ({html.escape(match.source_context)})"

    author = html.escape(match.author)
    post_url_escaped = html.escape(match.post_url, quote=True)
    ref_url_escaped = html.escape(match.referral_url)
    snippet_escaped = html.escape(match.snippet)

    status_line = f"{match.link_status.badge} <b>Status Link:</b> {html.escape(match.link_status.label)}"
    if match.status_reason:
        status_line += f"\nℹ️ <i>Info Cek:</i> {html.escape(match.status_reason)}"

    id_tag = f" <code>#{match.id}</code>" if match.id is not None else ""

    lines = [
        f"{match.platform.badge} <b>Claude Referral Ditemukan!</b>{id_tag}",
        f"📌 <b>Platform:</b> {platform_line}",
        f"👤 <b>Author:</b> {author}",
        status_line,
        "",
        "🔗 <b>Link Post:</b>",
        f'<a href="{post_url_escaped}">{post_url_escaped}</a>',
        "",
        "📋 <b>Link Referral (1-Klik Copy):</b>",
        f"<code>{ref_url_escaped}</code>",
    ]

    if snippet_escaped:
        lines.extend(["", f"📝 <i>Cuplikan:</i>\n<blockquote>{snippet_escaped}</blockquote>"])

    return "\n".join(lines)


def format_status_change_html(
    match: ReferralMatch, old_status: LinkStatus, new_status: LinkStatus
) -> str:
    """Format notification when a stored referral link changes status."""
    ref_url_escaped = html.escape(match.referral_url)
    post_url_escaped = html.escape(match.post_url, quote=True)
    id_tag = f"#{match.id} " if match.id is not None else ""
    lines = [
        f"🔔 <b>Perubahan Status Link Referral {id_tag}</b>",
        f"{old_status.badge} {html.escape(old_status.label)} ➡️ {new_status.badge} <b>{html.escape(new_status.label)}</b>",
    ]
    if match.status_reason:
        lines.append(f"ℹ️ <i>Alasan:</i> {html.escape(match.status_reason)}")
    lines.extend(
        [
            "",
            f"📋 <code>{ref_url_escaped}</code>",
            f'🔗 <a href="{post_url_escaped}">Buka Postingan ({html.escape(match.platform.label)})</a>',
        ]
    )
    return "\n".join(lines)


def format_links_list_pages(
    matches: list[ReferralMatch],
    stats: dict[str, int],
    status_filter: LinkStatus | None = None,
    max_chars: int = 3600,
) -> list[str]:
    """Format stored referral links grouped by status (Belum Dipakai vs Sudah Dipakai)."""
    header = (
        "📋 <b>Daftar Link Referral Claude</b>\n"
        f"🟢 Belum Dipakai: <b>{stats.get('available', 0)}</b> | "
        f"🔴 Sudah Dipakai: <b>{stats.get('used', 0)}</b> | "
        f"🟡 Cek Manual: <b>{stats.get('unknown', 0)}</b>\n"
    )

    sections: list[tuple[LinkStatus, str]] = [
        (LinkStatus.AVAILABLE, "🟢 <b>BELUM DIPAKAI (AKTIF)</b>"),
        (LinkStatus.USED, "🔴 <b>SUDAH DIPAKAI / EXPIRED</b>"),
        (LinkStatus.UNKNOWN, "🟡 <b>PERLU CEK MANUAL</b>"),
    ]
    if status_filter is not None:
        sections = [sec for sec in sections if sec[0] == status_filter]

    lines_all: list[str] = [header]
    has_any = False

    for sec_status, sec_title in sections:
        group = [m for m in matches if m.link_status == sec_status]
        if not group and status_filter is None:
            continue
        has_any = True
        lines_all.append(f"\n{sec_title} ({len(group)})")
        if not group:
            lines_all.append("<i>Tidak ada data.</i>")
            continue
        for idx, m in enumerate(group, start=1):
            id_str = f"#{m.id}" if m.id is not None else f"#{idx}"
            ref_esc = html.escape(m.referral_url)
            post_esc = html.escape(m.post_url, quote=True)
            reason_str = f" — <i>{html.escape(m.status_reason)}</i>" if m.status_reason else ""
            lines_all.append(
                f"{idx}. <b>{id_str}</b> {m.platform.badge} "
                f'<a href="{post_esc}">Post</a>{reason_str}\n'
                f"   <code>{ref_esc}</code>"
            )

    if not has_any:
        lines_all.append("\n📭 <i>Belum ada link referral yang tersimpan.</i>")

    pages: list[str] = []
    current = ""
    for line in lines_all:
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > max_chars and current:
            pages.append(current)
            current = line
        else:
            current = candidate
    if current:
        pages.append(current)
    return pages


def build_keyboard_spec(match: ReferralMatch) -> list[list[dict[str, Any]]]:
    """Build inline keyboard spec with 1-click copy, post link, and status toggle buttons."""
    rows: list[list[dict[str, Any]]] = []
    if 1 <= len(match.referral_url) <= 256:
        rows.append(
            [
                {
                    "text": "📋 Copy Link Referral (1-Klik)",
                    "copy_text": match.referral_url,
                }
            ]
        )
    rows.append(
        [
            {"text": "🔗 Buka Postingan", "url": match.post_url},
            {"text": "🚀 Buka Link Referral", "url": match.referral_url},
        ]
    )
    if match.id is not None:
        toggle_btn = (
            {"text": "✅ Tandai Belum Dipakai", "callback_data": f"mark_avail:{match.id}"}
            if match.link_status == LinkStatus.USED
            else {"text": "❌ Tandai Sudah Dipakai", "callback_data": f"mark_used:{match.id}"}
        )
        rows.append(
            [
                {"text": "🔄 Cek Status", "callback_data": f"recheck:{match.id}"},
                toggle_btn,
            ]
        )
    return rows


def build_list_keyboard_spec() -> list[list[dict[str, Any]]]:
    """Build filter & recheck inline keyboard for /list output."""
    return [
        [
            {"text": "📋 Semua", "callback_data": "list:all"},
            {"text": "🟢 Belum Dipakai", "callback_data": "list:available"},
            {"text": "🔴 Sudah Dipakai", "callback_data": "list:used"},
        ],
        [
            {"text": "🟡 Cek Manual", "callback_data": "list:unknown"},
            {"text": "🔄 Cek Ulang Semua", "callback_data": "recheck_all"},
        ],
    ]


def _spec_to_aiogram_markup(rows: list[list[dict[str, Any]]]) -> Any:
    from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

    inline_rows: list[list[InlineKeyboardButton]] = []
    for row in rows:
        btn_row: list[InlineKeyboardButton] = []
        for spec in row:
            if "copy_text" in spec:
                btn_row.append(
                    InlineKeyboardButton(
                        text=spec["text"],
                        copy_text=CopyTextButton(text=spec["copy_text"]),
                    )
                )
            elif "callback_data" in spec:
                btn_row.append(
                    InlineKeyboardButton(
                        text=spec["text"],
                        callback_data=spec["callback_data"],
                    )
                )
            else:
                btn_row.append(
                    InlineKeyboardButton(
                        text=spec["text"],
                        url=spec["url"],
                    )
                )
        inline_rows.append(btn_row)
    return InlineKeyboardMarkup(inline_keyboard=inline_rows)


def build_aiogram_keyboard(match: ReferralMatch) -> Any:
    """Convert match keyboard spec into an aiogram InlineKeyboardMarkup."""
    return _spec_to_aiogram_markup(build_keyboard_spec(match))


def build_list_aiogram_keyboard() -> Any:
    """Convert /list keyboard spec into an aiogram InlineKeyboardMarkup."""
    return _spec_to_aiogram_markup(build_list_keyboard_spec())


def format_menu_html(paused: bool, interval_seconds: int, stats: dict[str, int]) -> str:
    """Format the /menu hub showing bot state and quick feature overview."""
    state_label = "⏸️ Dijeda" if paused else f"🟢 Aktif (tiap {interval_seconds} detik)"
    return "\n".join(
        [
            "☰ <b>Menu Semua Fitur Bot</b>",
            f"⚙️ <b>Status:</b> {state_label}",
            f"📦 <b>Ringkasan Link:</b> 🟢 Aktif: <b>{stats.get('available', 0)}</b> | "
            f"🔴 Dipakai: <b>{stats.get('used', 0)}</b> | "
            f"🟡 Cek Manual: <b>{stats.get('unknown', 0)}</b>",
            "",
            "Pilih fitur lewat tombol di bawah ini atau ikon <b>≡ Menu (Garis 3)</b> di sebelah kolom ketik pesan:",
        ]
    )


def build_menu_keyboard_spec(paused: bool) -> list[list[dict[str, Any]]]:
    """Build inline keyboard specification for the /menu feature hub."""
    pause_btn = (
        {"text": "▶️ Lanjutkan Bot", "callback_data": "menu_act:toggle_pause"}
        if paused
        else {"text": "⏸️ Jeda Bot", "callback_data": "menu_act:toggle_pause"}
    )
    return [
        [
            {"text": "📋 Daftar Semua Link", "callback_data": "menu_act:list"},
            {"text": "🟢 Hanya Link Aktif", "callback_data": "menu_act:list_avail"},
        ],
        [
            {"text": "🔍 Scan Sekarang", "callback_data": "menu_act:scan"},
            {"text": "🩺 Cek Semua Link", "callback_data": "menu_act:check"},
        ],
        [
            {"text": "📊 Status Scraper", "callback_data": "menu_act:status"},
            {"text": "🕒 5 Terakhir", "callback_data": "menu_act:recent"},
        ],
        [pause_btn],
    ]


def build_menu_aiogram_keyboard(paused: bool) -> Any:
    """Convert /menu keyboard spec into an aiogram InlineKeyboardMarkup."""
    return _spec_to_aiogram_markup(build_menu_keyboard_spec(paused))


def build_reply_menu_keyboard() -> Any:
    """Build persistent quick-access ReplyKeyboardMarkup with ☰ Semua Fitur button."""
    from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

    rows = [
        [KeyboardButton(text=label) for label in row]
        for row in REPLY_MENU_LAYOUT
    ]
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Pilih fitur atau ketik perintah...",
    )
