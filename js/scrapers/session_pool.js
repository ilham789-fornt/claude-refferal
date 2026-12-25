export function parseProxyConfig(proxy) {
  const raw = String(proxy || "").trim();
  if (!raw) return null;
  let normalized = raw;
  if (!normalized.includes("://")) normalized = `http://${normalized}`;
  let parsed;
  try {
    parsed = new URL(normalized);
  } catch {
    return null;
  }
  if (!parsed.hostname) return null;
  const config = {
    server: `${parsed.protocol}//${parsed.hostname}${parsed.port ? `:${parsed.port}` : ""}`,
  };
  if (parsed.username) config.username = decodeURIComponent(parsed.username);
  if (parsed.password) config.password = decodeURIComponent(parsed.password);
  return config;
}

export function maskProxy(proxy) {
  const config = parseProxyConfig(proxy);
  return config ? config.server : "direct";
}

export class SessionPool {
  constructor(sessions = [], proxies = [], cooldownSeconds = 300, logger = console) {
    this.logger = logger;
    this.slots = [];
    const proxyList = (proxies || []).map((p) => String(p || "").trim()).filter(Boolean);
    for (const raw of sessions || []) {
      if (!raw || typeof raw !== "object") continue;
      const idx = this.slots.length;
      const proxy =
        String(raw.proxy || "").trim() ||
        (proxyList.length > 0 ? proxyList[idx % proxyList.length] : null);
      this.slots.push({
        index: idx,
        label: String(raw.label || `session-${idx + 1}`),
        data: { ...raw },
        proxy: proxy || null,
        proxyConfig: parseProxyConfig(proxy),
        failures: 0,
        emptyStreak: 0,
        cooldownUntilMs: 0,
        lastError: "",
        cooldownSeconds: Math.max(1, Number(cooldownSeconds) || 300),
        maxCooldownSeconds: 1800,
      });
    }
    this._cursor = 0;
  }

  get length() {
    return this.slots.length;
  }

  acquire() {
    if (this.slots.length === 0) return null;
    const now = Date.now();
    const total = this.slots.length;
    for (let offset = 0; offset < total; offset += 1) {
      const idx = (this._cursor + offset) % total;
      const slot = this.slots[idx];
      if (slot.cooldownUntilMs <= now) {
        this._cursor = (idx + 1) % total;
        return slot;
      }
    }
    return null;
  }

  markSuccess(slot) {
    slot.failures = 0;
    slot.emptyStreak = 0;
    slot.lastError = "";
    slot.cooldownUntilMs = 0;
  }

  markFailure(slot, reason = "", cooldownSeconds = null) {
    slot.failures += 1;
    slot.emptyStreak = 0;
    slot.lastError = String(reason || "").slice(0, 240);
    const duration =
      cooldownSeconds === null
        ? slot.cooldownSeconds * 2 ** Math.min(slot.failures - 1, 3)
        : Number(cooldownSeconds);
    const clamped = Math.min(Math.max(1, duration), slot.maxCooldownSeconds);
    slot.cooldownUntilMs = Date.now() + clamped * 1000;
    this.logger.warn(
      `Session ${slot.label} (proxy=${maskProxy(slot.proxy)}) masuk cooldown ${Math.round(
        clamped
      )}s: ${slot.lastError || "unknown"}`
    );
  }

  recordEmpty(slot, reason = "0 hasil", threshold = 2) {
    slot.emptyStreak += 1;
    if (slot.emptyStreak >= threshold) {
      this.markFailure(slot, reason);
      return true;
    }
    return false;
  }

  allCooling() {
    if (this.slots.length === 0) return true;
    const now = Date.now();
    return this.slots.every((slot) => slot.cooldownUntilMs > now);
  }

  statusSummary() {
    const now = Date.now();
    return this.slots
      .map(
        (slot) =>
          `${slot.label}@${maskProxy(slot.proxy)}:${
            slot.cooldownUntilMs > now ? "cooling" : "ready"
          }`
      )
      .join(", ");
  }
}
