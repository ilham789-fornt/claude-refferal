import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { Platform } from "../models.js";
import { RedditScraper } from "../scrapers/reddit.js";
import { ThreadsScraper } from "../scrapers/threads.js";
import { parseBingRssXml, unwrapBingUrl } from "../scrapers/web_fallback.js";
import { XTwitterScraper } from "../scrapers/x_twitter.js";

describe("scrapers parsers", () => {
  it("unwraps Bing /ck/a base64 target URL and parses X RSS items", () => {
    const target = "https://x.com/mossot4f/status/2136304193891963007";
    const token =
      "a1" + Buffer.from(target, "utf8").toString("base64").replace(/=+$/, "");
    const bingHref = `https://www.bing.com/ck/a?u=${encodeURIComponent(token)}`;
    assert.equal(unwrapBingUrl(bingHref), target);

    const xml = `
      <rss><channel><item>
        <title>moss on X</title>
        <link>${bingHref}</link>
        <description>Free claude pass https://claude.ai/referral/Hk7QkPu6rQ</description>
        <pubDate>Fri, 25 Dec 2026 10:00:00 GMT</pubDate>
      </item></channel></rss>
    `;
    const posts = parseBingRssXml(xml, Platform.X);
    assert.equal(posts.length, 1);
    assert.equal(posts[0].postUrl, target);
    assert.equal(posts[0].author, "@mossot4f");
    assert.equal(posts[0].postId, "2136304193891963007");
  });

  it("extracts referral card URLs from X GraphQL payloads and builds clean fast query", () => {
    const scraper = new XTwitterScraper({
      xEnabled: true,
      searchQueries: ["https://claude.ai/referral/", "claude.ai/referral"],
    });
    const fastQuery = scraper._buildFastQuery();
    assert.match(fastQuery, /https:\/\/claude\.ai\/referral/);
    assert.match(fastQuery, /claude\.ai\/referral/);

    const payload = {
      data: {
        tweetResult: {
          result: {
            __typename: "Tweet",
            legacy: {
              id_str: "999000111",
              full_text: "Free claude 7 days https://t.co/abc",
              created_at: "Fri Dec 25 10:00:00 +0000 2026",
              entities: {
                urls: [{ url: "https://t.co/abc", expanded_url: "https://t.co/abc" }],
              },
            },
            core: {
              user_results: {
                result: { legacy: { screen_name: "naoyuki_okada" } },
              },
            },
            card: {
              legacy: {
                binding_values: [
                  {
                    key: "card_url",
                    value: { string_value: "https://claude.ai/referral/CardCode88" },
                  },
                ],
              },
            },
          },
        },
      },
    };
    const posts = XTwitterScraper.extractFromGraphql(payload);
    assert.equal(posts.length, 1);
    assert.equal(posts[0].author, "@naoyuki_okada");
    assert.ok(posts[0].candidateUrls.includes("https://claude.ai/referral/CardCode88"));
  });

  it("converts Reddit JSON submissions into SocialPost objects", () => {
    const payload = {
      data: {
        children: [
          {
            data: {
              id: "abc123",
              subreddit: "ClaudeAI",
              author: "dev_user",
              title: "Sharing 2 Claude Pro guest passes",
              selftext: "Grab here: https://claude.ai/referral/RedditPass1",
              permalink: "/r/ClaudeAI/comments/abc123/sharing/",
              created_utc: 1798192800,
            },
          },
        ],
      },
    };
    const posts = RedditScraper.parseListingPayload(payload);
    assert.equal(posts.length, 1);
    assert.equal(posts[0].author, "u/dev_user");
    assert.equal(posts[0].sourceContext, "r/ClaudeAI");
    assert.match(posts[0].text, /RedditPass1/);
  });

  it("normalizes redundant URL queries for Threads search", () => {
    const tScraper = new ThreadsScraper({
      threadsEnabled: true,
      searchQueries: [
        "https://claude.ai/referral/",
        "claude.ai/referral",
        "claude invite pass",
      ],
    });
    assert.deepEqual(tScraper._buildThreadsQueries(), [
      "claude.ai/referral",
      "claude invite pass",
    ]);
  });
});
