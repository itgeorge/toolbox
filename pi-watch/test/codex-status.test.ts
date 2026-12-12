import assert from "node:assert/strict";
import { test } from "node:test";
import { formatCodexStatus, registerCodexStatus } from "../src/codex-status.ts";

type Handler = (...args: any[]) => any;
const token = `header.${btoa(JSON.stringify({
  "https://api.openai.com/auth": { chatgpt_account_id: "fake-account" },
}))}.signature`;
const sessionReset = new Date(2026, 10, 24, 3, 7).getTime() / 1000;
const weeklyReset = new Date(2026, 10, 24, 2, 23).getTime() / 1000;
const expected = "Session: 65% left (resets 03:07) | Weekly: 34% left (resets Tue 02:23)";
const usage = {
  session: { remainingPercent: 65, resetAt: sessionReset },
  weekly: { remainingPercent: 34, resetAt: weeklyReset },
};
const response = () => new Response(JSON.stringify({ rate_limit: {
  primary_window: { used_percent: 35, limit_window_seconds: 18_000, reset_at: sessionReset },
  secondary_window: { used_percent: 66, limit_window_seconds: 604_800, reset_at: weeklyReset },
} }));
const flush = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); };

function harness(mode = "tui", provider: string | undefined = "openai-codex") {
  const events = new Map<string, Handler>();
  const statuses = new Map<string, string>();
  let tokenCalls = 0;
  const ctx = {
    mode,
    model: provider ? { provider } : undefined,
    ui: { setStatus(key: string, value: string | undefined) {
      if (value === undefined) statuses.delete(key); else statuses.set(key, value);
    } },
    modelRegistry: { async getApiKeyForProvider(name: string) {
      assert.equal(name, "openai-codex");
      tokenCalls++;
      return token;
    } },
  };
  registerCodexStatus({ on(name: string, handler: Handler) { events.set(name, handler); } } as any);
  const emit = (name: string, event = {}) => events.get(name)?.(event, ctx);
  const select = (next: string) => {
    ctx.model = { provider: next };
    emit("model_select", { model: ctx.model });
  };
  return { ctx, statuses, emit, select, tokenCalls: () => tokenCalls };
}

test("formats remaining percentages with local 24-hour reset times and English weekly weekday", () => {
  assert.equal(formatCodexStatus(usage), expected);
  assert.equal(formatCodexStatus({ ...usage, session: { ...usage.session, remainingPercent: 0 } }),
    expected.replace("65%", "0%"));
  assert.match(formatCodexStatus({ ...usage, session: { ...usage.session, remainingPercent: 65.12345 } }), /65\.12% left/);
});

test("starts only at session_start, checks immediately, and refreshes every minute without overlapping", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const fetch = t.mock.method(globalThis, "fetch", async () => response());
  const app = harness();
  t.after(() => app.emit("session_shutdown"));
  assert.equal(fetch.mock.callCount(), 0);
  app.emit("session_start");
  await flush();
  assert.equal(app.statuses.get("codex-usage"), expected);
  assert.equal(fetch.mock.callCount(), 1);
  app.select("openai-codex");
  await flush();
  assert.equal(fetch.mock.callCount(), 1, "switching between Codex models keeps the same poller");
  t.mock.timers.tick(59_999);
  await flush();
  assert.equal(fetch.mock.callCount(), 1);
  t.mock.timers.tick(1);
  await flush();
  assert.equal(fetch.mock.callCount(), 2);
  assert.equal(app.tokenCalls(), 2, "resolves current credential on each poll");
});

test("does not poll in RPC/print/JSON modes, for other providers, or without a model", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => { throw new Error("unexpected fetch"); });
  for (const [mode, provider] of [
    ["rpc", "openai-codex"], ["print", "openai-codex"], ["json", "openai-codex"],
    ["tui", "openai"], ["tui", "anthropic"], ["tui", ""],
  ]) {
    const app = harness(mode, provider);
    app.emit("session_start");
    await flush();
    assert.equal(app.statuses.size, 0);
    assert.equal(app.tokenCalls(), 0);
    app.emit("session_shutdown");
  }
  assert.equal(fetch.mock.callCount(), 0);
});

test("switching providers clears status, aborts requests, and suppresses late results", async t => {
  let complete!: (value: Response) => void;
  let signal!: AbortSignal;
  t.mock.method(globalThis, "fetch", async (_url: any, init: any) => {
    signal = init.signal;
    return new Promise<Response>(resolve => { complete = resolve; });
  });
  const app = harness();
  t.after(() => app.emit("session_shutdown"));
  app.emit("session_start");
  await flush();
  app.select("anthropic");
  assert.equal(app.statuses.size, 0);
  assert.equal(signal.aborted, true);
  complete(response());
  await flush();
  assert.equal(app.statuses.size, 0);
  app.select("openai-codex");
  await flush();
  complete(response());
  await flush();
  assert.equal(app.statuses.get("codex-usage"), expected);
});

test("a failed refresh replaces stale values with unavailable and recovers on the next poll", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let fail = false;
  t.mock.method(globalThis, "fetch", async () => {
    if (fail) throw new Error(`private-token: ${token}`);
    return response();
  });
  const app = harness();
  t.after(() => app.emit("session_shutdown"));
  app.emit("session_start");
  await flush();
  assert.equal(app.statuses.get("codex-usage"), expected);
  fail = true;
  t.mock.timers.tick(60_000);
  await flush();
  assert.equal(app.statuses.get("codex-usage"), "Codex usage unavailable");
  fail = false;
  t.mock.timers.tick(60_000);
  await flush();
  assert.equal(app.statuses.get("codex-usage"), expected);
});

test("a hung request times out after ten seconds, does not overlap, and can retry", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let signal!: AbortSignal;
  let hung = true;
  const fetch = t.mock.method(globalThis, "fetch", async (_url: any, init: any) => {
    signal = init.signal;
    return hung ? new Promise<Response>(() => {}) : response();
  });
  const app = harness();
  t.after(() => app.emit("session_shutdown"));
  app.emit("session_start");
  await flush();
  t.mock.timers.tick(9_999);
  await flush();
  assert.equal(signal.aborted, false);
  assert.equal(fetch.mock.callCount(), 1);
  t.mock.timers.tick(1);
  await flush();
  assert.equal(signal.aborted, true);
  assert.equal(app.statuses.get("codex-usage"), "Codex usage unavailable");
  hung = false;
  t.mock.timers.tick(60_000);
  await flush();
  assert.equal(fetch.mock.callCount(), 2);
  assert.equal(app.statuses.get("codex-usage"), expected);
});

test("shutdown clears the status and timer; late responses cannot restart polling", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let complete!: (value: Response) => void;
  let signal!: AbortSignal;
  const fetch = t.mock.method(globalThis, "fetch", async (_url: any, init: any) => {
    signal = init.signal;
    return new Promise<Response>(resolve => { complete = resolve; });
  });
  const app = harness();
  app.emit("session_start");
  await flush();
  app.emit("session_shutdown");
  assert.equal(signal.aborted, true);
  assert.equal(app.statuses.size, 0);
  complete(response());
  await flush();
  t.mock.timers.tick(120_000);
  await flush();
  assert.equal(app.statuses.size, 0);
  assert.equal(fetch.mock.callCount(), 1);
  app.select("openai-codex");
  await flush();
  assert.equal(fetch.mock.callCount(), 1);
});

test("leaving Codex while idle cancels the next refresh", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const fetch = t.mock.method(globalThis, "fetch", async () => response());
  const app = harness();
  t.after(() => app.emit("session_shutdown"));
  app.emit("session_start");
  await flush();
  app.select("openai");
  assert.equal(app.statuses.size, 0);
  t.mock.timers.tick(120_000);
  await flush();
  assert.equal(fetch.mock.callCount(), 1);
});
