export const Platform = Object.freeze({
  X: "x",
  THREADS: "threads",
  REDDIT: "reddit",
  BLUESKY: "bluesky",
  HACKERNEWS: "hackernews",
  MASTODON: "mastodon",
  GITHUB: "github",
  WEB: "web",
});

export function platformLabel(platform) {
  switch (platform) {
    case Platform.X:
      return "X (Twitter)";
    case Platform.THREADS:
      return "Threads";
    case Platform.REDDIT:
      return "Reddit";
    case Platform.BLUESKY:
      return "Bluesky";
    case Platform.HACKERNEWS:
      return "Hacker News";
    case Platform.MASTODON:
      return "Mastodon";
    case Platform.GITHUB:
      return "GitHub";
    case Platform.WEB:
      return "Web Search (Gemini AI)";
    default:
      return String(platform);
  }
}

export function platformBadge(platform) {
  switch (platform) {
    case Platform.X:
      return "𝕏";
    case Platform.THREADS:
      return "🧵";
    case Platform.REDDIT:
      return "👽";
    case Platform.BLUESKY:
      return "🦋";
    case Platform.HACKERNEWS:
      return "🟧";
    case Platform.MASTODON:
      return "🐘";
    case Platform.GITHUB:
      return "🐙";
    case Platform.WEB:
      return "🌐";
    default:
      return "🔗";
  }
}

export const LinkStatus = Object.freeze({
  AVAILABLE: "available",
  USED: "used",
  UNKNOWN: "unknown",
});

export function linkStatusLabel(status) {
  switch (status) {
    case LinkStatus.AVAILABLE:
      return "Belum Dipakai (Aktif)";
    case LinkStatus.USED:
      return "Sudah Dipakai / Expired";
    default:
      return "Perlu Cek Manual";
  }
}

export function linkStatusBadge(status) {
  switch (status) {
    case LinkStatus.AVAILABLE:
      return "🟢";
    case LinkStatus.USED:
      return "🔴";
    default:
      return "🟡";
  }
}
