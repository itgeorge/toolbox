import { strict as assert } from "node:assert";
import { test } from "node:test";
import { createCodexCheck, readCodexUsage } from "../src/codex.ts";

const SESSION = 18_000;
const WEEKLY = 604_800;
const accountId = "account-secret";
const tokenSecret = "token-secret";
const token = `header.${btoa(JSON.stringify({ "https://api.openai.com/auth": { chatgpt_account_id: accountId } }))}.signature`;

function response(primary: unknown, secondary: unknown, status = 200, body?: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body ?? ({ rate_limit: { primary_window: primary, secondary_window: secondary } }),
  } as Response;
}

function window(used_percent: unknown, limit_window_seconds: unknown, reset_at: unknown) {
  return { used_percent, limit_window_seconds, reset_at };
}

function check(options: Partial<Parameters<typeof createCodexCheck>[0]> = {}, fetchImpl?: typeof fetch) {
  return createCodexCheck({
    sessionPercent: 20,
    getToken: async () => token,
    fetch: fetchImpl ?? (async () => response(window(0, SESSION, 1), window(0, WEEKLY, 2))),
    ...options,
  });
}

test("structured usage reader identifies swapped windows by duration and returns numeric values", async () => {
  const usage = await readCodexUsage({
    getToken: async () => token,
    fetch: async () => response(window(66, WEEKLY, 22), window(35, SESSION, 11)),
  }, new AbortController().signal);
  assert.deepEqual(usage, {
    session: { remainingPercent: 65, resetAt: 11 },
    weekly: { remainingPercent: 34, resetAt: 22 },
  });
});

test("structured usage reader rejects invalid windows instead of presenting misleading values", async () => {
  for (const bad of [
    response(window(35, SESSION, 11), undefined),
    response(window(35, SESSION, 11), window(66, SESSION, 22)),
    response(window(-1, SESSION, 11), window(66, WEEKLY, 22)),
    response(window(35, SESSION, 11), window(101, WEEKLY, 22)),
    response(window(35, SESSION, 11), window(66, WEEKLY, "bad")),
  ]) {
    await assert.rejects(readCodexUsage({ getToken: async () => token, fetch: async () => bad },
      new AbortController().signal), /window/i);
  }
});

test("requires at least one enabled threshold and validates configured percentages", async () => {
  assert.throws(() => createCodexCheck({ getToken: async () => token }), /threshold/i);
  for (const value of [-1, 101, Number.NaN, Number.POSITIVE_INFINITY]) {
    assert.throws(() => createCodexCheck({ sessionPercent: value, getToken: async () => token }), /threshold/i);
  }
});

test("threshold is inclusive and samples contain remaining percentage, threshold, and reset", async () => {
  const poll = check({ sessionPercent: 20 }, async () => response(window(80, SESSION, 1_793_929_210), undefined));
  const [sample] = await poll(new AbortController().signal);
  assert.equal(sample.triggered, true);
  assert.equal(sample.key, "codexusage:session:1793929210");
  assert.match(sample.message, /20% remaining/i);
  assert.match(sample.message, /20%/);
  assert.match(sample.message, /2026|1793929210/);
});

test("triggers below the threshold", async () => {
  const poll = check({ sessionPercent: 20 }, async () => response(window(81, SESSION, 3), undefined));
  assert.equal((await poll(new AbortController().signal))[0].triggered, true);
});

test("produces false samples above threshold and identifies session and weekly by duration", async () => {
  const poll = check({ sessionPercent: 20, weeklyPercent: 4 }, async () => response(
    window(79, SESSION, 11), window(95, WEEKLY, 22),
  ));
  const samples = await poll(new AbortController().signal);
  assert.deepEqual(samples.map(({ key, triggered }) => [key, triggered]), [
    ["codexusage:session:11", false],
    ["codexusage:weekly:22", false],
  ]);
});

test("disabled windows need not exist and reset timestamps rearm the stable key", async () => {
  const poll = check({ sessionPercent: 50, weeklyPercent: undefined }, async () => response(window(60, SESSION, 1), undefined));
  const first = await poll(new AbortController().signal);
  const second = await check({ sessionPercent: 50, weeklyPercent: undefined }, async () => response(window(60, SESSION, 2), undefined))(new AbortController().signal);
  assert.equal(first.length, 1);
  assert.notEqual(first[0].key, second[0].key);
});

test("rejects malformed enabled windows and duration mismatches as monitoring errors", async () => {
  for (const bad of [
    response(undefined, undefined),
    response(window("bad", SESSION, 1), undefined),
    response(window(10, WEEKLY, 1), undefined),
    response(window(10, SESSION, "bad"), undefined),
  ]) {
    await assert.rejects(check({ sessionPercent: 20 }, async () => bad)(new AbortController().signal), /codex|usage|window|monitor/i);
  }
});

test("reports HTTP failures without exposing response bodies or credentials", async () => {
  await assert.rejects(
    check({}, async () => response(undefined, undefined, 401, { secret: tokenSecret }))(new AbortController().signal),
    (error: Error) => !error.message.includes(tokenSecret) && !error.message.includes(accountId) && /401/.test(error.message),
  );
});

test("resolves token for each poll and passes parent abort signal with redirect protection", async () => {
  let tokenCalls = 0;
  const signals: AbortSignal[] = [];
  const headers: Headers[] = [];
  const poll = createCodexCheck({
    sessionPercent: 20,
    getToken: async () => { tokenCalls++; return token; },
    fetch: async (_url, init) => {
      signals.push(init?.signal as AbortSignal);
      headers.push(new Headers(init?.headers));
      assert.equal(init?.redirect, "error");
      return response(window(0, SESSION, tokenCalls), undefined);
    },
  });
  const controller = new AbortController();
  await poll(controller.signal);
  await poll(controller.signal);
  assert.equal(tokenCalls, 2);
  assert.deepEqual(signals, [controller.signal, controller.signal]);
  assert.equal(headers[0].get("authorization"), `Bearer ${token}`);
  assert.equal(headers[0].get("chatgpt-account-id"), accountId);
});
