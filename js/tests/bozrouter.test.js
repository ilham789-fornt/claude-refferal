import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { GeminiAgent } from "../gemini_agent.js";
import { Platform } from "../models.js";

function makeSettings(overrides = {}) {
  return {
    bozrouterApiKey: "sk-boz-test",
    bozrouterBaseUrl: "https://api.bozrouter.com/v1",
    bozrouterModel: "deepseek-v4.1-flash-1214",
    bozrouterWebDiscovery: false,
    geminiApiKey: null,
    geminiModel: "gemini-2.5-flash-lite",
    geminiAiExtractor: true,
    geminiMaxDailyCalls: 10,
    geminiWebDiscovery: true,
    geminiWebSearchIntervalSeconds: 300,
    geminiMaxDailySearches: 2,
    requestTimeoutSeconds: 15,
    searchQueries: ["claude.ai/referral"],
    ...overrides,
  };
}

describe("BozRouter OpenAI-compatible AI provider", () => {
  it("uses BozRouter chat completions for obfuscated referral extraction", async () => {
    const calls = [];
    const fakeFetch = async (url, init) => {
      calls.push({ url: String(url), init, body: JSON.parse(init.body) });
      return new Response(
        JSON.stringify({
          choices: [
            {
              message: {
                content:
                  '{"referral_urls":["https://claude.ai/referral/BozCode77"]}',
              },
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    };

    const agent = new GeminiAgent(makeSettings(), fakeFetch);
    const matches = await agent.extractMatchesFromPost(
      {
        platform: Platform.X,
        postId: "1",
        postUrl: "https://x.com/a/status/1",
        author: "@a",
        text: "Claude referral pass gratis: claude[.]ai/referral/BozCode77",
        candidateUrls: [],
        createdAt: new Date().toISOString(),
      },
      true
    );

    assert.equal(calls.length, 1);
    assert.equal(
      calls[0].url,
      "https://api.bozrouter.com/v1/chat/completions"
    );
    assert.equal(calls[0].init.headers.Authorization, "Bearer sk-boz-test");
    assert.equal(calls[0].body.model, "deepseek-v4.1-flash-1214");
    assert.equal(calls[0].body.response_format.type, "json_object");
    assert.equal(matches.length, 1);
    assert.equal(matches[0].referralUrl, "https://claude.ai/referral/BozCode77");
  });

  it("retries without response_format when a routed model rejects it", async () => {
    const bodies = [];
    const fakeFetch = async (_url, init) => {
      const body = JSON.parse(init.body);
      bodies.push(body);
      if (bodies.length === 1) {
        return new Response(
          JSON.stringify({ error: { message: "response_format unsupported" } }),
          { status: 400 }
        );
      }
      return new Response(
        JSON.stringify({
          choices: [
            { message: { content: '{"referral_urls":["https://claude.ai/invite/Retry99"]}' } },
          ],
        }),
        { status: 200 }
      );
    };

    const agent = new GeminiAgent(makeSettings(), fakeFetch);
    const matches = await agent.extractMatchesFromPost(
      {
        platform: Platform.REDDIT,
        postId: "2",
        postUrl: "https://reddit.com/r/ClaudeAI/comments/2",
        author: "u/test",
        text: "Free Claude guest pass invite code here",
        candidateUrls: [],
        createdAt: new Date().toISOString(),
      },
      false
    );

    assert.equal(bodies.length, 2);
    assert.ok("response_format" in bodies[0]);
    assert.ok(!("response_format" in bodies[1]));
    assert.equal(matches.length, 1);
    assert.equal(matches[0].referralUrl, "https://claude.ai/invite/Retry99");
  });

  it("supports BozRouter discovery only when explicitly enabled, and prefers Gemini when available", async () => {
    const [b1] = new GeminiAgent(makeSettings()).discoveryStatusSummary();
    assert.equal(b1, false);

    const calls = [];
    const fakeFetch = async (url, init) => {
      calls.push(String(url));
      return new Response(
        JSON.stringify({
          choices: [
            {
              message: {
                content:
                  '```json\n[{"post_url":"https://example.com/post/1","referral_url":"https://claude.ai/referral/Disc99","author":"blog","snippet":"fresh"}]\n```',
              },
            },
          ],
        }),
        { status: 200 }
      );
    };

    const bozAgent = new GeminiAgent(
      makeSettings({ bozrouterWebDiscovery: true }),
      fakeFetch
    );
    const [ready, desc] = bozAgent.discoveryStatusSummary();
    assert.equal(ready, true);
    assert.match(desc, /BozRouter/);
    assert.match(desc, /tanpa live search/);

    const posts = await bozAgent.discoverWebPosts();
    assert.equal(calls.length, 1);
    assert.match(calls[0], /\/chat\/completions$/);
    assert.equal(posts.length, 1);
    assert.equal(posts[0].postUrl, "https://example.com/post/1");
    assert.equal(posts[0].sourceContext, "bozrouter-discovery");
    assert.deepEqual(posts[0].candidateUrls, ["https://claude.ai/referral/Disc99"]);

    const both = new GeminiAgent(
      makeSettings({ geminiApiKey: "gem-key", bozrouterWebDiscovery: true }),
      fakeFetch
    );
    const [bothDiscoverReady, bothDesc] = both.discoveryStatusSummary();
    assert.equal(bothDiscoverReady, true);
    assert.match(bothDesc, /Gemini/);
  });

  it("reports configured provider in status summary", () => {
    const agent = new GeminiAgent(makeSettings());
    const [ready, desc] = agent.extractorStatusSummary();
    assert.equal(ready, true);
    assert.match(desc, /BozRouter\/deepseek-v4\.1-flash-1214/);
  });
});
