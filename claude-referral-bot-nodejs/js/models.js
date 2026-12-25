export const Platform = Object.freeze({
  X: "x",
  THREADS: "threads",
  REDDIT: "reddit",
});

export function platformLabel(platform) {
  switch (platform) {
    case Platform.X:
      return "X (Twitter)";
    case Platform.THREADS:
      return "Threads";
    case Platform.REDDIT:
      return "Reddit";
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
