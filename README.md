# Claude Referral Scraper Telegram Bot

Bot Telegram multi-agent yang memantau **X (Twitter)**, **Threads**, **Reddit**, **Bluesky (Jetstream Real-Time)**, **Hacker News**, **Mastodon**, **GitHub**, serta pencarian web **Gemini AI (`gemini-2.5-flash-lite`)** untuk menemukan link referral/invite **Claude** segar, mengecek otomatis apakah link masih aktif atau sudah dipakai, lalu mengirimkannya ke Telegram lengkap dengan **Link Post**, **Status Link**, dan tombol **1-Klik Copy Link Referral**.

## Fitur Utama

- **Scan Otomatis Cepat (`POLL_INTERVAL_SECONDS=6`)**: Agent paralel mengecek semua sumber sekaligus tanpa saling menunggu.
- **Sumber Real-Time Terbuka (Ringan, Jalan Tanpa Chrome di Panel Node.js)**:
  - **Bluesky Jetstream WebSocket**: Streaming real-time postingan publik Bluesky tanpa API key/login.
  - **Hacker News (Algolia API)**, **Mastodon (Fediverse Public Tag API)**, **GitHub Issues Search**, dan **Reddit**.
- **AI Smart Agent (BozRouter / Gemini)**:
  - **BozRouter (`BOZROUTER_API_KEY`, opsional, prioritas utama)**: gateway OpenAI-compatible `https://api.bozrouter.com/v1` (default model `deepseek-v4.1-flash-1214`). Dipakai untuk AI Extractor.
  - **Gemini Flash-Lite (`GEMINI_API_KEY`, opsional, fallback)**: model hemat biaya **`gemini-2.5-flash-lite`**, juga dipakai untuk web discovery dengan Google Search grounding.
  - **AI Extractor (`GEMINI_AI_EXTRACTOR=true`)**: Hanya dipanggil untuk postingan segar yang menyamarkan/memecah kode (0 token untuk postingan biasa & post lama), dibatasi limit harian `GEMINI_MAX_DAILY_CALLS`.
  - **Web Discovery (`GEMINI_WEB_DISCOVERY=true`)**: Pencarian web luas dengan tool `google_search` Gemini secara berkala (`GEMINI_WEB_SEARCH_INTERVAL_SECONDS=300`) dan batas aman harian (`GEMINI_MAX_DAILY_SEARCHES=40`). Jika hanya punya BozRouter, set `BOZROUTER_WEB_DISCOVERY=true` untuk mode tanpa live search.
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
  - **Session Pool + Rotasi Proxy**: Banyak akun X/Threads + proxy per sesi (round-robin, cooldown/backoff otomatis, proxy credential tidak pernah ditulis ke log).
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

## Cara Pakai Bot (Panduan Lengkap)

Panduan ini berlaku untuk versi **Python** maupun **Node.js**; keduanya memakai file `.env` dan perintah Telegram yang sama.

### 1. Siapkan Bot Telegram

1. Buka **@BotFather** di Telegram, kirim `/newbot`, lalu ikuti langkahnya.
2. Salin token yang diberikan ke `.env`:
   ```env
   TELEGRAM_BOT_TOKEN=1234567890:AAF...
   ```
3. Tentukan chat tujuan (opsional):
   - Isi `TELEGRAM_CHAT_ID` dengan ID chat pribadi/grup/channel Anda, atau
   - Biarkan `TELEGRAM_CHAT_ID` dan `TELEGRAM_ALLOWED_CHAT_IDS` kosong terlebih dahulu, jalankan bot, lalu kirim `/start` ke bot. ID chat akan muncul di balasan dan otomatis terdaftar.
   - Jika `TELEGRAM_ALLOWED_CHAT_IDS` sudah diisi, pastikan ID chat Anda ada di daftar tersebut (pisahkan dengan koma). Jika tidak, bot akan membalas `⛔ Chat ini tidak diizinkan`.

### 2. Isi Konfigurasi `.env`

Semua variabel konfigurasi sudah tersedia di `.env` (dan contoh dokumentasinya ada di `.env.example`). Nilai yang paling penting:

| Variabel | Fungsi | Contoh/nilai umum |
|---|---|---|
| `POLL_INTERVAL_SECONDS` | Jeda antar siklus scan | `30` (lebih kecil = lebih cepat, lebih rawan rate-limit) |
| `FAST_MODE` | Pakai jalur cepat Playwright/live tab | `true` |
| `SECONDARY_SCAN_INTERVAL_SECONDS` | Jeda scan tambahan (Home/profil) | `120` |
| `MAX_POST_AGE_MINUTES` | Batas umur post agar tidak mengirim link basi | `15` |
| `SEARCH_QUERIES` | Kata kunci/prefix URL yang dicari | `claude.ai/referral,claude.ai/invite` |
| `DB_PATH` | Lokasi database SQLite untuk dedup & status link | `data/referrals.db` |
| `X_ENABLED` / `THREADS_ENABLED` / `REDDIT_ENABLED` | Aktif/nonaktifkan sumber | `true` |
| `X_AUTH_TOKEN`, `X_CT0` | Cookie sesi X (cara termudah) | dari Cookie-Editor `x.com` |
| `THREADS_SESSIONID`, `THREADS_CSRFTOKEN`, `THREADS_DS_USER_ID` | Cookie sesi Threads | dari Cookie-Editor `threads.com` |
| `*_SESSION_POOL`, `*_PROXY_POOL` | Banyak akun + rotasi proxy (opsional) | lihat bagian Session Pool di bawah |
| `SESSION_COOLDOWN_SECONDS` | Cooldown dasar sesi setelah error/rate-limit | `300` |
| `PLAYWRIGHT_HEADLESS` | Jalankan browser tanpa jendela | `true`; coba `false` jika X/Threads sering ditolak |
| `WEB_SEARCH_FALLBACK` | Fallback pencarian web jika browser/API gagal | `true` |
| `AUTO_CHECK_LINKS` | Cek otomatis link aktif/sudah dipakai | `true` |
| `BOZROUTER_API_KEY` / `GEMINI_API_KEY` | AI extractor & web discovery (opsional) | kosongkan jika tidak dipakai |

Catatan: `TELEGRAM_BOT_TOKEN`, cookie, dan API key bersifat rahasia. Jangan pernah membagikan file `.env` atau mengunggahnya ke repositori publik.

### 3. Login/Siapkan Sesi X & Threads

Pilih salah satu cara untuk setiap platform:

1. **Cookie browser (disarankan untuk pemula)**
   - Install ekstensi **Cookie-Editor** di Chrome, login ke `x.com` / `threads.com`.
   - Export cookie, lalu isi `X_AUTH_TOKEN` + `X_CT0` untuk X dan `THREADS_SESSIONID` + `THREADS_CSRFTOKEN` + `THREADS_DS_USER_ID` untuk Threads di `.env`.
2. **Login manual sekali lewat Playwright** (butuh mesin dengan Chrome dan tampilan desktop):
   ```bash
   source .venv/bin/activate
   python scripts/save_auth_cookies.py x
   python scripts/save_auth_cookies.py threads
   ```
   Login di jendela browser yang terbuka, tekan ENTER di terminal setelah masuk beranda. Session tersimpan di `auth_states/x_state.json` / `auth_states/threads_state.json`.
3. **API resmi** (jika punya): isi `X_BEARER_TOKEN` atau `THREADS_ACCESS_TOKEN`.
4. **Banyak akun**: isi `X_SESSION_POOL` / `THREADS_SESSION_POOL` dan proxy (lihat bagian **Session Pool + Rotasi Proxy** di bawah). Jika pool kosong, bot otomatis memakai satu sesi lama.

Bot **tidak** menembus CAPTCHA/2FA. Jika login meminta verifikasi, selesaikan manual di browser lalu tempel cookie/session-nya.

### 4. Jalankan Bot

**Python — cara termudah:**
```bash
python3 start.py
```
Script akan membuat `.venv` bila perlu, menginstal dependensi, lalu menjalankan bot. Untuk mengubah token, query referral, atau cookie kapan saja:
```bash
python3 start.py --setup
```

**Python — manual:**
```bash
source .venv/bin/activate
PYTHONPATH=src python -m claude_referral_bot.main
```

**Node.js:**
```bash
npm install
npm start
```

Cek kesiapan konfigurasi/scraper tanpa menjalankan bot:
```bash
python3 start.py --check-only     # cek .env & dependensi
python3 start.py --diagnose       # probe semua sumber & tampilkan status
npm run diagnose                  # versi Node.js
```

### 5. Pakai dari Telegram

1. Kirim `/start` ke bot Anda. Bot akan membalas status sumber (X, Threads, Reddit, dll.) dan mendaftarkan chat Anda sebagai penerima notifikasi.
2. Kirim `/status` untuk memastikan scraper siap dan melihat ringkasan link.
3. Kirim `/scan` untuk memaksa satu kali scan manual dan menguji apakah notifikasi masuk.
4. Saat bot menemukan link referral baru yang segar, Anda akan menerima pesan berisi:
   - Link referral + tombol **📋 Copy Link Referral (1-Klik)**
   - Tombol **🔗 Buka Postingan**
   - Status link: **🟢 Belum Dipakai (Aktif)**, **🔴 Sudah Dipakai / Expired**, atau **🟡 Perlu Cek Manual**
   - Tombol **🔄 Cek Status**, **❌ Tandai Sudah Dipakai**, **✅ Tandai Belum Dipakai**
5. Alur harian yang umum:
   - `/list` atau `/list aktif` → lihat link yang masih tersedia
   - `/recent` → lihat 5 link terakhir
   - `/check` → cek ulang semua link aktif/manual sekarang
   - `/used <id>` / `/avail <id>` → koreksi status manual jika perlu
   - `/pause` dan `/resume` → hentikan/lanjutkan monitoring tanpa mematikan proses
   - Tombol **≡ Menu (Garis 3)** di pojok kiri bawah membuka semua fitur dengan sekali tap.

### 6. Cara Kerja & Tips Operasional

- **Monitoring otomatis**: setiap `POLL_INTERVAL_SECONDS`, bot mengambil post terbaru dari semua sumber yang aktif secara paralel, memfilter umur post (`MAX_POST_AGE_MINUTES`), mengekstrak link referral, mengecek status link, lalu mengirim notifikasi hanya untuk link baru.
- **Deduplikasi**: link dan post yang sudah pernah diproses disimpan di `DB_PATH` (`data/referrals.db`) sehingga tidak dikirim berulang.
- **X & Threads**: memakai sesi cookie/login. Jika Anda ingin interval cepat (misalnya 6 detik) berjalan 24 jam, gunakan session pool beberapa akun + proxy residential yang berbeda per akun. Perkiraan minimal pada interval 6 detik: **3 akun X + 3 akun Threads** (disarankan 4–5 akun per platform); pada interval 30 detik seperti default `.env`, 1–2 akun per platform umumnya cukup.
- **Reddit**: tidak butuh akun; memakai endpoint publik/browser dengan throttle internal ±45 detik dan fallback mirror/RSS.
- **Resource ringan**: Bluesky, Hacker News, Mastodon, dan GitHub berjalan lewat API/WebSocket tanpa Chrome. X/Threads membutuhkan Chrome/Chromium untuk mode Playwright live.
- **AI opsional**: tanpa `BOZROUTER_API_KEY`/`GEMINI_API_KEY`, bot tetap menemukan link URL yang ditulis normal. AI membantu memecahkan link yang disamarkan (misalnya `claude[.]ai`).

### 7. Troubleshooting Cepat

| Gejala | Pengecekan |
|---|---|
| Bot tidak membalas `/start` | Pastikan `TELEGRAM_BOT_TOKEN` benar, bot sudah di-start, dan ID chat ada di `TELEGRAM_ALLOWED_CHAT_IDS`/`TELEGRAM_CHAT_ID`. |
| Status X/Threads `Belum dikonfigurasi` | Isi cookie/session atau jalankan `scripts/save_auth_cookies.py`. |
| X/Threads `0 post`, redirect login, atau 429 | Cookie expired atau sesi kena rate-limit. Perbarui cookie, coba `PLAYWRIGHT_HEADLESS=false`, atau tambah akun/proxy di session pool. Cek log cooldown. |
| `Playwright Chromium/Chrome tidak ditemukan` | Install ulang browser: `playwright install chromium`, atau pakai API/fallback di panel tanpa Chrome. |
| Link referral tidak masuk Telegram | Pastikan post masih dalam `MAX_POST_AGE_MINUTES`, link belum pernah dikirim (cek `/list`), dan sumber aktif (`/status`). Link yang terlalu lama memang sengaja diabaikan. |
| Link selalu `🟡 Perlu Cek Manual` | Halaman Claude/Cloudflare membatasi pengecekan otomatis; cek manual lewat tombol link, lalu tandai dengan `/used` atau `/avail`. |
| Reddit 403/error | Wajar pada IP tertentu; bot otomatis mencoba RSS/mirror dan throttle. Coba lagi atau kurangi frekuensi scan. |
| AI tidak jalan | Isi `BOZROUTER_API_KEY` atau `GEMINI_API_KEY`, lalu cek `python3 start.py --diagnose` / `npm run ai:check`. |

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

### (Opsional) Session Pool + Rotasi Proxy X & Threads

Versi Python dan Node.js mendukung banyak sesi akun sekaligus. Jika variabel pool dibiarkan kosong, bot tetap kompatibel dengan satu cookie/session lama (`X_AUTH_TOKEN`/`X_CT0`, `THREADS_SESSIONID`, atau username/password).

Isi di `.env` (JSON satu baris, bungkus dengan kutip tunggal):

```env
X_SESSION_POOL='[{"label":"x-1","auth_token":"TOKEN_1","ct0":"CT0_1"},{"label":"x-2","auth_token":"TOKEN_2","ct0":"CT0_2"}]'
X_PROXY_POOL='http://user:pass@ip1:8080,http://user:pass@ip2:8080'
THREADS_SESSION_POOL='[{"label":"th-1","sessionid":"SESSIONID_1","csrftoken":"CSRF_1","ds_user_id":"ID_1"}]'
THREADS_PROXY_POOL='http://user:pass@ip1:8080,http://user:pass@ip2:8080'
SESSION_COOLDOWN_SECONDS=300
```

- Format `X_SESSION_POOL` / `THREADS_SESSION_POOL` boleh berupa array JSON atau objek `{"sessions":[...]}`. Entri juga bisa memakai `username`/`password` (plus `email` untuk X) dan `storage_state_path` bila login lewat form.
- Proxy boleh ditempel di entri sesi (`"proxy": "http://..."`) atau diisi di `*_PROXY_POOL`; proxy global dipasangkan berurutan sesuai index sesi dan **pinned** ke sesi tersebut. Disarankan proxy residential/mobile yang sesuai lokasi akun; jangan memakai satu IP untuk semua akun.
- Sesuai desain anti-bypass, bot tidak menyelesaikan CAPTCHA/2FA otomatis. Login manual sekali atau tempel cookie dari browser.
- Sesi yang error/kena rate-limit masuk **cooldown** dengan backoff (dasar `SESSION_COOLDOWN_SECONDS`, maksimal 1800 detik). Sesi dengan hasil kosong berulang juga didinginkan. Saat semua sesi cooldown, scan platform tersebut dilewati untuk siklus itu (tidak memaksa request).
- Log hanya menampilkan host:port proxy (username/password disamarkan).
- Reddit tidak memakai login/session pool; scraper Reddit tetap dibatasi throttle internal ±45 detik.

### AI Extractor via BozRouter (Opsional)

Isi di `.env`:

```env
BOZROUTER_API_KEY=sk-boz-...
BOZROUTER_BASE_URL=https://api.bozrouter.com/v1
BOZROUTER_MODEL=deepseek-v4.1-flash-1214
BOZROUTER_WEB_DISCOVERY=false
```

Jika `BOZROUTER_API_KEY` terisi, AI Extractor otomatis memakai BozRouter (prioritas di atas Gemini). Cek koneksi + daftar model:

```bash
npm run ai:check
```

Catatan: BozRouter tidak menyediakan Google Search grounding seperti Gemini. Untuk web discovery live, tetap isi `GEMINI_API_KEY`; atau set `BOZROUTER_WEB_DISCOVERY=true` jika mau memakai BozRouter tanpa live search.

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
