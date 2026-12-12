import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const extension = path.join(root, "src", "index.ts");
const localCli = path.join(root, "node_modules", "@earendil-works", "pi-coding-agent", "dist", "cli.js");
const cli = process.env.PI_WATCH_PI_CLI || localCli;
const token = "pi-watch-smoke";
const timeoutMs = 90_000;

assert.ok(existsSync(extension), `Missing extension entry: ${extension}`);
assert.ok(existsSync(cli), `Pi CLI not found: ${cli}; set PI_WATCH_PI_CLI to cli.js`);

class RpcProcess {
  constructor() {
    this.child = spawn(process.execPath, [cli,
      "--mode", "rpc", "--no-session", "--no-extensions", "-e", extension,
      "--no-skills", "--no-prompt-templates", "--no-themes", "--no-mcp",
      "--no-context-files", "--no-builtin-tools", "--approve",
    ], { cwd: root, stdio: ["pipe", "pipe", "ignore"] });
    this.pending = new Map();
    this.buffer = "";
    this.nextId = 1;
    this.closed = new Promise((resolve) => this.child.once("close", (code, signal) => resolve({ code, signal })));
    this.child.once("error", (error) => this.failAll(new Error(`Could not start Pi: ${error.message}`)));
    this.child.stdout.setEncoding("utf8");
    this.child.stdout.on("data", chunk => this.onData(chunk));
    this.child.stdout.on("error", error => this.failAll(new Error(`Pi RPC stdout failed: ${error.message}`)));
  }

  failAll(error) {
    for (const pending of this.pending.values()) pending.reject(error);
    this.pending.clear();
  }

  onData(chunk) {
    this.buffer += chunk;
    let newline;
    while ((newline = this.buffer.indexOf("\n")) !== -1) {
      let line = this.buffer.slice(0, newline);
      this.buffer = this.buffer.slice(newline + 1);
      if (line.endsWith("\r")) line = line.slice(0, -1);
      if (!line) return this.failAll(new Error("Pi emitted an empty RPC record"));
      let record;
      try { record = JSON.parse(line); }
      catch { return this.failAll(new Error("Pi emitted invalid JSONL")); }
      if (record?.type !== "response" || typeof record.id !== "string") continue;
      const pending = this.pending.get(record.id);
      if (!pending) continue;
      this.pending.delete(record.id);
      clearTimeout(pending.timer);
      pending.resolve(record);
    }
    if (this.buffer.length > 1_000_000) this.failAll(new Error("Pi RPC record exceeded 1 MB"));
  }

  async command(type, fields = {}, timeout = 10_000) {
    const id = `smoke-${this.nextId++}`;
    const result = new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`Pi RPC ${type} timed out`));
      }, timeout);
      this.pending.set(id, { resolve, reject, timer });
    });
    const line = JSON.stringify({ id, type, ...fields }) + "\n";
    if (!this.child.stdin.write(line)) await new Promise((resolve, reject) => {
      this.child.stdin.once("drain", resolve);
      this.child.stdin.once("error", reject);
    });
    const response = await result;
    assert.equal(response.success, true, `Pi RPC ${type} failed`);
    return response.data;
  }

  async close() {
    this.child.stdin.end();
    const timeout = setTimeout(() => this.child.kill(), 5_000);
    const result = await this.closed;
    clearTimeout(timeout);
    if (result.code !== 0 && result.signal === null) throw new Error(`Pi exited with status ${result.code}`);
  }

  kill() {
    this.failAll(new Error("Smoke test aborted"));
    this.child.kill();
  }
}

async function waitFor(check, description, deadline) {
  while (Date.now() < deadline) {
    const value = await check();
    if (value) return value;
    await new Promise(resolve => setTimeout(resolve, 250));
  }
  throw new Error(`Timed out waiting for ${description}`);
}

async function run() {
  const deadline = Date.now() + timeoutMs;
  const rpc = new RpcProcess();
  let success = false;
  try {
    const commands = await rpc.command("get_commands");
    assert.ok(commands.commands?.some(command => command.name === "watch" && command.source === "extension"),
      "watch command was not registered");

    const prompt = await rpc.command("prompt", {
      message: `/watch exec -- node -e 'console.log("${token}")'`,
    });
    assert.equal(prompt.disposition, "handled", "watch command prompt was not handled");

    const custom = await waitFor(async () => {
      const { messages } = await rpc.command("get_messages");
      return messages?.find(message => message.customType === "pi-watch" &&
        JSON.stringify(message).includes(token));
    }, "watch completion message", deadline);
    assert.ok(custom, "watch completion did not contain smoke output");

    const state = await rpc.command("get_state");
    assert.equal(state.isStreaming, false, "handled command unexpectedly started an agent run");
    const { messages } = await rpc.command("get_messages");
    assert.ok(!messages?.some(message => message.role === "assistant"), "watch prompt created an assistant message");

    const startWatch = async () => rpc.command("prompt", {
      message: `/watch --every 60s exec -- node -e "setTimeout(()=>console.log('active'),30000)"`,
    });
    assert.equal((await startWatch()).disposition, "handled");
    await new Promise(resolve => setTimeout(resolve, 150));
    assert.equal((await rpc.command("prompt", { message: "/watch stop all" })).disposition, "handled",
      "active watch could not be stopped");

    assert.equal((await startWatch()).disposition, "handled");
    await new Promise(resolve => setTimeout(resolve, 150));
    const switched = await rpc.command("new_session");
    assert.equal(switched.cancelled, false, "new_session was canceled");
    const freshState = await rpc.command("get_state");
    assert.equal(freshState.isStreaming, false);
    const freshMessages = await rpc.command("get_messages");
    assert.equal(freshMessages.messages?.length ?? 0, 0, "new session did not start empty");

    success = true;
    await rpc.close();
    console.log("Pi RPC smoke passed: watch command, handled prompt, completion notification, idle state, stop, and new_session cleanup.");
  } finally {
    if (!success) rpc.kill();
  }
}

run().catch(error => {
  console.error(`Pi RPC smoke failed: ${error instanceof Error ? error.message : "unknown error"}`);
  process.exitCode = 1;
});
