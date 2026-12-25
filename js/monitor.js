import {
  compileExtraPatterns,
  extractMatchesFromPost,
  isPostFresh,
} from "./extractor.js";
import { ClaudeLinkChecker } from "./link_checker.js";
import { LinkStatus } from "./models.js";

function withTimeout(promise, ms, label) {
  let timer = null;
  const timeoutPromise = new Promise((_, reject) => {
    timer = setTimeout(() => {
      const err = new Error(`Timeout (>${Math.round(ms / 1000)}s) on ${label}`);
      err.name = "TimeoutError";
      reject(err);
    }, ms);
    if (typeof timer.unref === "function") timer.unref();
  });
  return Promise.race([promise, timeoutPromise]).finally(() => {
    if (timer) clearTimeout(timer);
  });
}

export class ReferralMonitor {
  /**
   * Runs periodic social media scans every N seconds, auto-checks link status,
   * persists seen posts & matches, and triggers Telegram notifications.
   */
  constructor({
    settings,
    storage,
    scrapers,
    onMatch,
    linkChecker = null,
    onStatusChange = null,
    geminiAgent = null,
  }) {
    this.settings = settings;
    this.storage = storage;
    this.scrapers = scrapers;
    this.onMatch = onMatch;
    this.linkChecker = linkChecker || new ClaudeLinkChecker(settings);
    this.onStatusChange = onStatusChange;
    this.geminiAgent = geminiAgent;

    this._extraPatterns = compileExtraPatterns(settings.extraReferralRegex || []);
    this._scanMutex = Promise.resolve();
    this._recheckMutex = Promise.resolve();
    this._lastRecheckMs = Date.now();

    this._stopped = true;
    this._loopPromise = null;
    this._sleepResolve = null;
    this._sleepTimer = null;

    this.lastScanAt = null;
    this.lastResults = {};
  }

  _withScanLock(fn) {
    const run = this._scanMutex.then(fn, fn);
    this._scanMutex = run.catch(() => {});
    return run;
  }

  _withRecheckLock(fn) {
    const run = this._recheckMutex.then(fn, fn);
    this._recheckMutex = run.catch(() => {});
    return run;
  }

  async checkSingleMatch(match) {
    const res = await this.linkChecker.checkUrl(match.referralUrl);
    match.linkStatus = res.status;
    match.statusReason = res.reason;
    match.lastCheckedAt = res.checkedAt;
    if (match.id !== null && match.id !== undefined) {
      const updated = await this.storage.updateLinkStatus(
        match.id,
        res.status,
        res.reason,
        res.checkedAt
      );
      if (updated) return updated;
    }
    return match;
  }

  async scanOnce() {
    return this._withScanLock(async () => {
      const statsBefore = await this.storage.getStats();
      const isInitialSeed = statsBefore.total === 0;

      const newMatches = [];
      const results = [];
      const seenInCycle = new Set();
      let notifiedCount = 0;

      const checkTimeoutMs = (this.settings.linkCheckTimeoutSeconds || 4) * 1000;

      const checkWithTimeout = async (match) => {
        if (!this.settings.autoCheckLinks) return;
        try {
          await withTimeout(this.checkSingleMatch(match), checkTimeoutMs, "checkUrl");
        } catch (err) {
          if (err?.name === "TimeoutError") {
            match.linkStatus = LinkStatus.UNKNOWN;
            match.statusReason = `Cek cepat >${this.settings.linkCheckTimeoutSeconds}s — tekan Cek Status`;
          } else {
            match.linkStatus = LinkStatus.UNKNOWN;
            match.statusReason = `Error cek link: ${err?.message || err}`;
          }
        }
      };

      const runScraper = async (scraper) => {
        const [ready, reason] = scraper.statusSummary();
        if (!ready) {
          return {
            result: {
              platform: scraper.platform,
              postsScanned: 0,
              matchesFound: 0,
              error: null,
              skippedReason: reason,
            },
            posts: [],
          };
        }
        try {
          const posts = await withTimeout(
            scraper.fetchRecentPosts(),
            45_000,
            scraper.platform
          );
          return {
            result: {
              platform: scraper.platform,
              postsScanned: posts.length,
              matchesFound: 0,
              error: null,
              skippedReason: null,
            },
            posts,
          };
        } catch (err) {
          if (err?.name === "TimeoutError") {
            console.warn(`[monitor] Scraper timeout (>45s) on ${scraper.platform}`);
            return {
              result: {
                platform: scraper.platform,
                postsScanned: 0,
                matchesFound: 0,
                error: "Timeout (>45s)",
                skippedReason: null,
              },
              posts: [],
            };
          }
          console.warn(
            `[monitor] Scraper error on ${scraper.platform}: ${err?.message || err}`
          );
          return {
            result: {
              platform: scraper.platform,
              postsScanned: 0,
              matchesFound: 0,
              error: err?.message || String(err),
              skippedReason: null,
            },
            posts: [],
          };
        }
      };

      // Serialize post-processing per completing scraper so fast platforms
      // notify immediately without race conditions on seenInCycle/notifiedCount.
      let processChain = Promise.resolve();

      const processPlatformResult = async ({ result, posts }) => {
        const unseenPosts = await this.storage.filterUnseenPosts(posts);
        const platformCandidates = [];
        const checkedPostsLog = [];

        for (const post of unseenPosts) {
          if (
            !isPostFresh(
              post,
              this.settings.maxPostAgeHours,
              this.settings.maxPostAgeMinutes
            )
          ) {
            checkedPostsLog.push([post.platform, post.postUrl, "stale"]);
            continue;
          }

          let extracted = extractMatchesFromPost(
            post,
            this.settings.referralStrictUrlOnly,
            this._extraPatterns
          );
          if (extracted.length === 0 && this.geminiAgent) {
            extracted = await this.geminiAgent.extractMatchesFromPost(
              post,
              this.settings.referralStrictUrlOnly,
              this._extraPatterns
            );
          }
          if (extracted.length === 0) {
            checkedPostsLog.push([post.platform, post.postUrl, "no_valid_referral"]);
            continue;
          }

          checkedPostsLog.push([post.platform, post.postUrl, "matched"]);
          for (const match of extracted) {
            const dedupKey = this.settings.dedupByReferralUrl
              ? match.referralUrl
              : `${match.platform}:${match.postUrl}:${match.referralUrl}`;
            if (seenInCycle.has(dedupKey)) continue;

            if (
              await this.storage.isDuplicate(
                match,
                this.settings.dedupByReferralUrl
              )
            ) {
              continue;
            }

            seenInCycle.add(dedupKey);
            platformCandidates.push(match);
          }
        }

        if (checkedPostsLog.length > 0) {
          await this.storage.markPostsSeen(checkedPostsLog);
        }

        if (platformCandidates.length > 0 && this.settings.autoCheckLinks) {
          await Promise.all(platformCandidates.map((m) => checkWithTimeout(m)));
        }

        for (const match of platformCandidates) {
          const isNew = await this.storage.recordIfNew(
            match,
            this.settings.dedupByReferralUrl
          );
          if (!isNew) continue;

          result.matchesFound += 1;
          newMatches.push(match);

          let shouldNotify =
            this.settings.notifyUsedLinks || match.linkStatus !== LinkStatus.USED;
          if (
            isInitialSeed &&
            notifiedCount >= this.settings.maxInitialNotifications
          ) {
            shouldNotify = false;
          }

          if (shouldNotify) {
            notifiedCount += 1;
            try {
              await this.onMatch(match);
            } catch (err) {
              console.error(
                `[monitor] Failed to deliver Telegram notification for ${match.referralUrl}:`,
                err
              );
            }
          }
        }

        results.push(result);
        this.lastResults[result.platform] = result;
      };

      const scraperTasks = this.scrapers.map((scraper) =>
        runScraper(scraper).then((outcome) => {
          const next = processChain.then(() => processPlatformResult(outcome));
          processChain = next.catch((err) => {
            console.error("[monitor] Error processing scraper outcome:", err);
          });
          return next;
        })
      );

      await Promise.all(scraperTasks);
      this.lastScanAt = new Date();
      return [newMatches, results];
    });
  }

  async recheckLinks(
    limit = null,
    staleSeconds = null,
    notifyChanges = true
  ) {
    return this._withRecheckLock(async () => {
      const batchLimit = limit || this.settings.recheckBatchSize || 5;
      const maxAge =
        staleSeconds === null || staleSeconds === undefined
          ? this.settings.recheckIntervalSeconds
          : staleSeconds;
      const candidates = await this.storage.listLinksForRecheck(batchLimit, maxAge);
      const changes = [];
      for (const match of candidates) {
        const oldStatus = match.linkStatus;
        const updated = await this.checkSingleMatch(match);
        const newStatus = updated.linkStatus;
        if (newStatus !== oldStatus) {
          changes.push([updated, oldStatus, newStatus]);
          if (
            notifyChanges &&
            this.settings.notifyStatusChanges &&
            this.onStatusChange
          ) {
            try {
              await this.onStatusChange(updated, oldStatus, newStatus);
            } catch (err) {
              console.error(
                `[monitor] Failed to notify status change for #${updated.id}:`,
                err
              );
            }
          }
        }
      }
      this._lastRecheckMs = Date.now();
      return changes;
    });
  }

  _interruptibleSleep(ms) {
    if (this._stopped) return Promise.resolve();
    return new Promise((resolve) => {
      this._sleepResolve = resolve;
      this._sleepTimer = setTimeout(() => {
        this._sleepTimer = null;
        this._sleepResolve = null;
        resolve();
      }, ms);
    });
  }

  async _loop() {
    console.info(
      `[monitor] Starting monitor loop (interval=${this.settings.pollIntervalSeconds}s, auto_check=${this.settings.autoCheckLinks})`
    );
    while (!this._stopped) {
      try {
        if (!(await this.storage.isPaused())) {
          await this.scanOnce();
          const recheckElapsedSec = (Date.now() - this._lastRecheckMs) / 1000;
          if (
            this.settings.autoCheckLinks &&
            recheckElapsedSec >= this.settings.recheckIntervalSeconds
          ) {
            await this.recheckLinks(null, null, true);
          }
        }
      } catch (err) {
        console.error("[monitor] Unhandled loop error:", err);
      }
      if (this._stopped) break;
      await this._interruptibleSleep(
        (this.settings.pollIntervalSeconds || 6) * 1000
      );
    }
  }

  start() {
    if (this._loopPromise) return;
    this._stopped = false;
    this._loopPromise = this._loop().finally(() => {
      this._loopPromise = null;
    });
  }

  async stop() {
    this._stopped = true;
    if (this._sleepTimer) {
      clearTimeout(this._sleepTimer);
      this._sleepTimer = null;
    }
    if (this._sleepResolve) {
      this._sleepResolve();
      this._sleepResolve = null;
    }
    if (this._loopPromise) {
      await this._loopPromise;
    }
    await this.linkChecker.close();
    for (const scraper of this.scrapers) {
      await scraper.close();
    }
  }
}
