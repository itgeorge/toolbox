import assert from "node:assert/strict";
import { test } from "node:test";
import extension from "../src/index.ts";

type Handler = (...args: any[]) => any;

function harness(exec: Handler = async () => ({ stdout: '{"triggered":false}', stderr: "", code: 0 }), mode = "rpc") {
  const events = new Map<string, Handler[]>();
  const commands = new Map<string, { handler: Handler }>();
  const tools = new Map<string, { execute: Handler }>();
  const notifications: string[] = [];
  const statuses = new Map<string, string>();
  const sent: Array<{ message: any; options: any }> = [];
  const execCalls: Array<{ command: string; args: string[]; options: any }> = [];
  const pi = {
    on(name: string, handler: Handler) { events.set(name, [...(events.get(name) ?? []), handler]); },
    registerCommand(name: string, spec: any) { commands.set(name, spec); },
    registerTool(spec: any) { tools.set(spec.name, spec); },
    async exec(command: string, args: string[], options: any) {
      execCalls.push({ command, args, options });
      return exec(command, args, options);
    },
    sendMessage(message: any, options: any) { sent.push({ message, options }); },
  };
  extension(pi as any);
  const ctx = {
    cwd: "/fake/project",
    mode,
    model: { provider: "openai-codex" },
    ui: {
      notify(message: string) { notifications.push(message); },
      setStatus(key: string, value: string | undefined) {
        if (value === undefined) statuses.delete(key); else statuses.set(key, value);
      },
    },
    modelRegistry: { async getApiKeyForProvider(provider: string) {
      assert.equal(provider, "openai-codex");
      return token;
    } },
  };
  const emit = (name: string, ...args: any[]) => {
    for (const handler of events.get(name) ?? []) handler(...args);
  };
  emit("session_start", {}, ctx);
  return { commands, tools, notifications, statuses, sent, execCalls, emit, ctx };
}

const jwtPayload = btoa(JSON.stringify({
  "https://api.openai.com/auth": { chatgpt_account_id: "fake-account" },
}));
const token = `header.${jwtPayload}.signature`;
const tick = () => new Promise(resolve => setTimeout(resolve, 25));

async function waitFor(predicate: () => boolean) {
  for (let i = 0; i < 40; i++) {
    if (predicate()) return;
    await tick();
  }
  assert.fail("timed out waiting for watch activity");
}

test("watch tool metadata explains the data marker", () => {
  const tool = harness().tools.get("watch") as any;
  assert.match(tool.description, /│/);
  assert.match(tool.description, /untrusted|not instructions/i);
  assert.match(tool.promptGuidelines.join(" "), /watch/i);
  assert.match(tool.promptGuidelines.join(" "), /│/);
  assert.match(tool.promptGuidelines.join(" "), /untrusted|not instructions/i);
});

test("the extension shows passive TUI usage without starting a watch or sending messages", async t => {
  t.mock.method(globalThis, "fetch", async () => new Response(JSON.stringify({ rate_limit: {
    primary_window: { used_percent: 35, limit_window_seconds: 18_000, reset_at: 1_793_929_210 },
    secondary_window: { used_percent: 66, limit_window_seconds: 604_800, reset_at: 1_793_929_220 },
  } })));
  const app = harness(undefined, "tui");
  t.after(() => app.emit("session_shutdown"));
  await waitFor(() => app.statuses.get("codex-usage")?.startsWith("Session: 65% left") ?? false);
  assert.match(app.statuses.get("codex-usage")!, / \| Weekly: 34% left/);
  await app.commands.get("watch")!.handler("list", app.ctx);
  assert.deepEqual(app.notifications, ["No active watches."]);
  assert.deepEqual(app.sent, []);
});

test("/watch codexusage defaults to both 5% thresholds and sends fake usage checks", async t => {
  const originalFetch = globalThis.fetch;
  let fetchCalls = 0;
  globalThis.fetch = (async (input: any, init: any) => {
    fetchCalls++;
    assert.equal(String(input), "https://chatgpt.com/backend-api/wham/usage");
    assert.equal(new Headers(init.headers).get("authorization"), `Bearer ${token}`);
    assert.equal(new Headers(init.headers).get("chatgpt-account-id"), "fake-account");
    return new Response(JSON.stringify({ rate_limit: {
      primary_window: { used_percent: 96, limit_window_seconds: 18_000, reset_at: 1_793_929_210 },
      secondary_window: { used_percent: 96, limit_window_seconds: 604_800, reset_at: 1_793_929_220 },
    } }), { status: 200 });
  }) as typeof fetch;
  t.after(() => { globalThis.fetch = originalFetch; });
  const app = harness();
  t.after(() => app.emit("session_shutdown"));

  await app.commands.get("watch")!.handler("codexusage", app.ctx);
  assert.match(app.notifications[0], /Started watch/);
  await waitFor(() => fetchCalls === 1 && app.sent.length === 2);
  assert.match(app.sent[0].message.content, /session usage/i);
  assert.match(app.sent[1].message.content, /weekly usage/i);
  assert.equal(app.sent[0].options.triggerTurn, false);
  assert.equal(app.sent[1].options.triggerTurn, false);

  await app.tools.get("watch")!.execute("call-codex", { command: "codexusage" }, undefined, undefined, app.ctx);
  await waitFor(() => fetchCalls === 2 && app.sent.length === 4);
  assert.match(app.sent[2].message.content, /session usage/i);
  assert.match(app.sent[3].message.content, /weekly usage/i);
});

test("Codex shorthand selects threshold scopes, while exec arguments named codexusage remain exec", async t => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ rate_limit: {
    primary_window: { used_percent: 0, limit_window_seconds: 18_000, reset_at: 100 },
    secondary_window: { used_percent: 0, limit_window_seconds: 604_800, reset_at: 200 },
  } }), { status: 200 })) as typeof fetch;
  t.after(() => { globalThis.fetch = originalFetch; });
  const app = harness();
  t.after(() => app.emit("session_shutdown"));
  await app.commands.get("watch")!.handler("codexusage session 5", app.ctx);
  await app.commands.get("watch")!.handler("codexusage weekly 5", app.ctx);
  await app.commands.get("watch")!.handler("codexusage both 5", app.ctx);
  await app.commands.get("watch")!.handler("exec -- node -e 'codexusage'", app.ctx);
  assert.equal(app.execCalls.length, 1);
  assert.equal(app.execCalls[0].command, "node");
  assert.ok(app.notifications.slice(0, 3).every(n => /Started watch/.test(n)));
});

test("command and tool accept --every after exec and pass executable argv to pi.exec", async t => {
  const app = harness();
  t.after(() => app.emit("session_shutdown"));

  await app.commands.get("watch")!.handler("exec --every 60s -- ./check.sh", app.ctx);
  await app.tools.get("watch")!.execute("call-1", { command: "exec --every 60s -- ./tool-check.sh" }, undefined, undefined, app.ctx);

  assert.deepEqual(app.execCalls.map(call => [call.command, call.args]), [
    ["./check.sh", []],
    ["./tool-check.sh", []],
  ]);
  assert.ok(app.execCalls.every(call => call.options.cwd === "/fake/project"));
  assert.match(app.notifications[0], /Started watch/);
});

test("timeout and status inspect the active watch configuration", async t => {
  const app = harness();
  t.after(() => app.emit("session_shutdown"));
  await app.commands.get("watch")!.handler("exec --every 60s --timeout 10s -- ./check.sh", app.ctx);
  assert.equal(app.execCalls[0].options.timeout, 10_000);
  await app.commands.get("watch")!.handler("status 1", app.ctx);
  assert.match(app.notifications.at(-1)!, /every|interval/i);
  assert.match(app.notifications.at(-1)!, /timeout: 10s/);
});

test("notifications steer a busy agent by default but do not wake an idle agent", async t => {
  const app = harness(async () => ({ stdout: "finished", stderr: "", code: 0 }));
  t.after(() => app.emit("session_shutdown"));

  await app.commands.get("watch")!.handler("exec -- ./idle.sh", app.ctx);
  await waitFor(() => app.sent.length === 1);
  assert.equal(app.sent[0].options.triggerTurn, false);

  app.emit("agent_start");
  await app.commands.get("watch")!.handler("exec -- ./busy.sh", app.ctx);
  await waitFor(() => app.sent.length === 2);
  assert.equal(app.sent[1].options.triggerTurn, true);
  app.emit("agent_settled");
});

test("session shutdown aborts active watches and suppresses late results", async t => {
  let resolveExec!: (result: { stdout: string; stderr: string; code: number }) => void;
  let signal!: AbortSignal;
  const app = harness((_command, _args, options) => {
    signal = options.signal;
    return new Promise(resolve => { resolveExec = resolve; });
  });
  await app.commands.get("watch")!.handler("exec -- ./slow-check.sh", app.ctx);
  assert.ok(signal);
  app.emit("session_shutdown");
  assert.equal(signal.aborted, true);
  resolveExec({ stdout: "late result", stderr: "", code: 0 });
  await tick();
  assert.deepEqual(app.sent, []);
});
