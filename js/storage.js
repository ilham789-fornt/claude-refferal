import fs from "node:fs/promises";
import path from "node:path";
import { LinkStatus, Platform } from "./models.js";

export class ReferralStorage {
  constructor(storePath) {
    this.storePath = path.resolve(storePath);
    this._mutex = Promise.resolve();
    this._data = {
      nextId: 1,
      matches: [],
      seenPosts: {},
      subscribers: [],
      paused: false,
    };
  }

  _withLock(fn) {
    const run = this._mutex.then(fn, fn);
    this._mutex = run.catch(() => {});
    return run;
  }

  async init() {
    return this._withLock(async () => {
      await fs.mkdir(path.dirname(this.storePath), { recursive: true });
      try {
        const raw = await fs.readFile(this.storePath, "utf8");
        const parsed = JSON.parse(raw);
        this._data = {
          nextId: Number(parsed.nextId) || 1,
          matches: Array.isArray(parsed.matches) ? parsed.matches : [],
          seenPosts: parsed.seenPosts && typeof parsed.seenPosts === "object" ? parsed.seenPosts : {},
          subscribers: Array.isArray(parsed.subscribers) ? parsed.subscribers : [],
          paused: Boolean(parsed.paused),
        };
      } catch (err) {
        if (err?.code !== "ENOENT") {
          throw err;
        }
        await this._flush();
      }
    });
  }

  async _flush() {
    const tmpPath = `${this.storePath}.tmp`;
    await fs.writeFile(tmpPath, JSON.stringify(this._data, null, 2), "utf8");
    await fs.rename(tmpPath, this.storePath);
  }

  _isDuplicateInternal(match, dedupByReferralUrl) {
    for (const m of this._data.matches) {
      if (
        m.platform === match.platform &&
        m.postUrl === match.postUrl &&
        m.referralUrl === match.referralUrl
      ) {
        return true;
      }
      if (dedupByReferralUrl && m.referralUrl === match.referralUrl) {
        return true;
      }
    }
    return false;
  }

  async isDuplicate(match, dedupByReferralUrl = true) {
    return this._withLock(async () =>
      this._isDuplicateInternal(match, dedupByReferralUrl)
    );
  }

  async recordIfNew(match, dedupByReferralUrl = true) {
    return this._withLock(async () => {
      if (this._isDuplicateInternal(match, dedupByReferralUrl)) return false;
      const saved = {
        ...match,
        id: this._data.nextId++,
      };
      match.id = saved.id;
      this._data.matches.push(saved);
      await this._flush();
      return true;
    });
  }

  async filterUnseenPosts(posts) {
    return this._withLock(async () =>
      posts.filter((p) => !(`${p.platform}:${p.postUrl}` in this._data.seenPosts))
    );
  }

  async markPostsSeen(items) {
    if (!items || items.length === 0) return;
    return this._withLock(async () => {
      const nowIso = new Date().toISOString();
      let changed = false;
      for (const [platform, postUrl, outcome] of items) {
        const key = `${platform}:${postUrl}`;
        if (!(key in this._data.seenPosts)) {
          this._data.seenPosts[key] = { outcome, checkedAt: nowIso };
          changed = true;
        }
      }
      // Cap seenPosts map to latest 10,000 entries to bound disk/memory growth
      const keys = Object.keys(this._data.seenPosts);
      if (keys.length > 10_000) {
        for (const k of keys.slice(0, keys.length - 8_000)) {
          delete this._data.seenPosts[k];
        }
        changed = true;
      }
      if (changed) await this._flush();
    });
  }

  async updateLinkStatus(matchId, status, reason = "", checkedAt = null) {
    const ts = checkedAt || new Date().toISOString();
    return this._withLock(async () => {
      const found = this._data.matches.find((m) => m.id === matchId);
      if (!found) return null;
      found.linkStatus = status;
      found.statusReason = reason;
      found.lastCheckedAt = ts;
      await this._flush();
      return { ...found };
    });
  }

  async getMatchById(matchId) {
    return this._withLock(async () => {
      const found = this._data.matches.find((m) => m.id === matchId);
      return found ? { ...found } : null;
    });
  }

  async listMatchesByStatus(status = null, limit = 50) {
    return this._withLock(async () => {
      const filtered = status
        ? this._data.matches.filter((m) => m.linkStatus === status)
        : this._data.matches;
      return filtered.slice(-limit).reverse().map((m) => ({ ...m }));
    });
  }

  async listLinksForRecheck(limit = 5, staleSeconds = 300) {
    return this._withLock(async () => {
      const cutoffMs = Date.now() - staleSeconds * 1000;
      const candidates = this._data.matches.filter((m) => {
        if (m.linkStatus !== LinkStatus.AVAILABLE && m.linkStatus !== LinkStatus.UNKNOWN) {
          return false;
        }
        if (!m.lastCheckedAt) return true;
        const t = Date.parse(m.lastCheckedAt);
        return Number.isNaN(t) || t <= cutoffMs;
      });
      candidates.sort((a, b) => {
        const ta = a.lastCheckedAt ? Date.parse(a.lastCheckedAt) : 0;
        const tb = b.lastCheckedAt ? Date.parse(b.lastCheckedAt) : 0;
        return ta - tb;
      });
      return candidates.slice(0, limit).map((m) => ({ ...m }));
    });
  }

  async recentMatches(limit = 5) {
    return this.listMatchesByStatus(null, limit);
  }

  async addSubscriber(chatId) {
    const idNum = Number(chatId);
    if (!Number.isSafeInteger(idNum)) return;
    return this._withLock(async () => {
      if (!this._data.subscribers.includes(idNum)) {
        this._data.subscribers.push(idNum);
        await this._flush();
      }
    });
  }

  async listSubscribers() {
    return this._withLock(async () => [...this._data.subscribers]);
  }

  async getStats() {
    return this._withLock(async () => {
      const stats = {
        total: this._data.matches.length,
        available: 0,
        used: 0,
        unknown: 0,
      };
      for (const p of Object.values(Platform)) {
        stats[p] = 0;
      }
      for (const m of this._data.matches) {
        stats[m.platform] = (stats[m.platform] || 0) + 1;
        if (m.linkStatus in stats) stats[m.linkStatus] += 1;
      }
      return stats;
    });
  }

  async setPaused(paused) {
    return this._withLock(async () => {
      this._data.paused = Boolean(paused);
      await this._flush();
    });
  }

  async isPaused() {
    return this._withLock(async () => Boolean(this._data.paused));
  }
}
