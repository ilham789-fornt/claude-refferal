# Claude Referral Scraper Telegram Bot

Bot Telegram multi-agent yang memantau **X (Twitter)**, **Threads**, **Reddit**, **Bluesky (Jetstream Real-Time)**, **Hacker News**, **Mastodon**, **GitHub**, serta pencarian web **Gemini AI (`gemini-2.5-flash-lite`)** untuk menemukan link referral/invite **Claude** segar, mengecek otomatis apakah link masih aktif atau sudah dipakai, lalu mengirimkannya ke Telegram lengkap dengan **Link Post**, **Status Link**, dan tombol **1-Klik Copy Link Referral**.

## Fitur Utama

- **Scan Otomatis Cepat (`POLL_INTERVAL_SECONDS=6`)**: Agent paralel mengecek semua sumber sekaligus tanpa saling menunggu.
- **Sumber Real-Time Terbuka (Ringan, Jalan Tanpa Chrome di Panel Node.js)**:
  - **Bluesky Jetstream WebSocket**: Streaming real-time postingan publik Bluesky tanpa API key/login.
  - **Hacker News (Algolia API)**, **Mastodon (Fediverse Public Tag API)**, **GitHub Issues Search**, dan **Reddit**.
- **Gemini Flash-Lite Smart Agent (`GEMINI_API_KEY` opsional)**:
  - Memakai model rendah hemat biaya **`gemini-2.5-flash-lite`**.
  - **AI Extractor (`GEMINI_AI_EXTRACTOR=true`)**: Hanya dipanggil untuk postingan segar yang menyamarkan/memecah kode (0 token untuk postingan biasa & post lama), dibatasi limit harian `GEMINI_MAX_DAILY_CALLS`.
  - **Web Discovery (`GEMINI_WEB_DISCOVERY=true`)**: Pencarian web luas dengan tool `google_search` Gemini secara berkala (`GEMINI_WEB_SEARCH_INTERVAL_SECONDS=300`) dan batas aman harian (`GEMINI_MAX_DAILY_SEARCHES=40`).
- **Auto-Unmask Gratis**: Menormalkan trik penulisan seperti `claude[.]ai`, `claude (dot) ai`, dan `hxxps://` otomatis sebelum memanggil AI.
- **Auto Cek Link Aktif vs Sudah Dipakai**:
  - Setiap link baru dicek otomatis (`AUTO_CHECK_LINKS=true`) untuk mendeteksi status **🟢 Belum Dipakai (Aktif)**, **🔴 Sudah Dipakai / Expired**, atau **🟡 Perlu Cek Manual** (jika halaman dibatasi login/Cloudflare).
  - Link yang masih aktif/manual akan dicek ulang berkala (`RECHECK_INTERVAL_SECONDS=300`) dan memberi notifikasi jika berubah menjadi sudah dipakai.
  - Dilengkapi tombol **🔄 Cek Status** dan **❌ Tandai Sudah Dipakai / ✅ Tandai Belum Dipakai** langsung di pesan Telegram.
- **Daftar Link (`/list`)**:
  - Menampilkan daftar terpisah antara link yang **🟢 Belum Dipakai** dan **🔴 Sudah Dipakai**, lengkap dengan tombol filter dan tap-to-copy.
- **One-Click Copy di Telegram**:
  - Tombol inline native Telegram (`CopyTextButton`) **📋 Copy Link Referral (1-Klik)** yang langsung menyalin link ke clipboard saat ditekan.
  - Format `<code>link_referral</code>` di pesan untuk tap-to-copy instan.
  - Tautan langsung ke **Link Post** asli + tombol **🔗 Buka Postingan**.
- **Hybrid Scraping**:
  - **Reddit**: Langsung berjalan gratis tanpa API key via Public JSON (`/r/.../new.json` & `/search.json`), opsional OAuth API.
  - **X (Twitter)**: Mendukung **Cookie `X_AUTH_TOKEN` + `X_CT0`** (dari Cookie-Editor), **Playwright Session** (`auth_states/x_state.json`), **X API v2** (`X_BEARER_TOKEN`), **Nitter RSS** (`X_NITTER_BASE_URL`), atau **Web Index Fallback** otomatis.
  - **Threads**: Mendukung **Cookie `THREADS_SESSIONID`**, **Playwright Session** (`auth_states/threads_state.json`), **Threads Graph API** (`THREADS_ACCESS_TOKEN`), atau **Web Index Fallback** otomatis.
- **Anti-Duplikat SQLite**: Menyimpan link, postingan, dan status link di `data/referrals.db`.

## Daftar Perintah Telegram

- Tombol **≡ Menu (Garis 3)** di pojok kiri bawah chat & keyboard cepat **☰ Semua Fitur** otomatis aktif untuk membuka semua fitur dengan 1 klik.
- `/menu` — Buka hub semua fitur (Daftar Link, Scan, Cek Status, Jeda/Lanjut)
- `/start` — Daftar chat & lihat ringkasan bot
- `/list` — Tampilkan daftar link **Belum Dipakai** vs **Sudah Dipakai** (bisa filter: `/list aktif`, `/list dipakai`, `/list manual`)
- `/check` — Cek ulang status semua link aktif/manual sekarang juga
- `/used <id>` / `/avail <id>` — Tandai status link `#id` secara manual
- `/status` — Cek status scraper & statistik link aktif/dipakai
- `/scan` — Jalankan pencarian manual sekarang
- `/recent` — Lihat 5 link referral terakhir
- `/pause` / `/resume` — Jeda / lanjutkan pemantauan otomatis

## Cara Cepat Menjalankan (1 Perintah)

Cukup jalankan satu script launcher berikut — otomatis membuat `.venv`, menginstal dependensi, lalu meminta **Token Bot Telegram**, **Chat ID** (opsional), dan **Referensi Link Referral** Anda:

```bash
cd /home/ilham/.gemini/antigravity/scratch/claude-referral-bot
python3 start.py
```
atau:
```bash
./run.sh
```

Untuk mengubah token, referensi link referral, atau menambah cookie X/Threads kapan saja:
```bash
python3 start.py --setup
```

## Instalasi Manual (Opsional)

```bash
cd claude-referral-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

Salin `.env.example` menjadi `.env` lalu isi `TELEGRAM_BOT_TOKEN` dari `@BotFather`:

```bash
cp .env.example .env
```

### (Opsional) Setup Session Browser untuk X & Threads

Jika Anda tidak menggunakan API resmi X/Threads, login sekali lewat script helper untuk menyimpan cookie session:

```bash
python scripts/save_auth_cookies.py x
python scripts/save_auth_cookies.py threads
```

### Jalankan Bot

```bash
PYTHONPATH=src python -m claude_referral_bot.main
```

Setelah berjalan, kirim `/start` ke bot Telegram Anda (atau isi `TELEGRAM_CHAT_ID` di `.env`) untuk mulai menerima notifikasi link referral Claude.

## Hosting di Panel Node.js (Pterodactyl / `yolks:nodejs_20` - `nodejs_24`)

Project ini sudah menyediakan versi **Node.js (`package.json`)** penuh dengan semua fitur yang sama (`monitor`, `extractor`, `link_checker`, `menu Garis 3`, `1-Klik Copy`, `seen_posts` anti-recheck post invalid):

1. **Docker Image di Panel**: Pilih `ghcr.io/parkervcp/yolks:nodejs_20` (atau `nodejs_22` / `nodejs_24`).
2. **Command Run**: Biarkan `npm start` (panel akan otomatis menjalankan `npm install` lalu `npm start` -> `node js/main.js`).
3. **File yang perlu di-upload (super ringan, tanpa `.venv` & tanpa file Python)**:
   - `package.json`
   - folder `js/`
   - `.env` (berisi token Telegram, query, dan cookie/token Anda)
   - (opsional) folder `auth_states/` jika Anda sudah menyimpan session login
4. **Cara membuat `.zip` super ringan dari folder project**:
   ```bash
   cd /home/ilham/.gemini/antigravity/scratch/claude-referral-bot
   zip -r claude-referral-bot-nodejs.zip package.json js .env auth_states -x "js/tests/*"
   ```
5. **Diagnostik Node.js**:
   ```bash
   npm run diagnose
   ```
6. **Catatan penting tentang X & Threads di Container Minimal (`yolks:nodejs_*`)**:
   - Container Docker Node.js standar di panel biasanya tidak memiliki binary Chromium/Chrome & library OS-nya (`libnss3`, dll). Bot tidak akan crash: ia otomatis menggunakan **X API v2 (`X_BEARER_TOKEN`)**, **Threads Graph API (`THREADS_ACCESS_TOKEN`)**, **Nitter (`X_NITTER_BASE_URL`)**, atau **Bing Web Index Fallback**.
   - Untuk X & Threads **real-time 5–10 detik via cookie Playwright**, jalankan di mesin/VPS yang punya Chrome/Chromium (seperti Ubuntu lokal atau container Playwright), atau isi `X_BEARER_TOKEN` / `THREADS_ACCESS_TOKEN` di `.env`.

## Hosting di VPS / Docker (Python + Playwright Penuh)

- **Docker / VPS**: Gunakan `Dockerfile` bawaan (`mcr.microsoft.com/playwright/python`) agar Chromium & semua library OS langsung tersedia.
