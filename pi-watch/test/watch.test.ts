import test from "node:test";
import assert from "node:assert/strict";
import { WatchManager, parseCommandLine, type ExecResult } from "../src/watch.js";

const tick = () => new Promise(r => setTimeout(r, 15));

test("parses quoted command argv without evaluating shell text", () => {
  assert.deepEqual(parseCommandLine("bash -lc 'sleep 60; echo hi'"), ["bash", "-lc", "sleep 60; echo hi"]);
  assert.throws(() => parseCommandLine("bash 'oops"));
});

test("one-shot completion notifies bounded output and leaves running list", async () => {
  const calls: string[] = [];
  const manager = new WatchManager(async argv => { calls.push(argv.join(" ")); return { stdout: "done\n\nnext", stderr: "", code: 0 }; }, (m) => calls.push(m));
  const watch = manager.start({ command: ["echo", "hi"] });
  assert.equal(watch.state, "running");
  await tick();
  assert.deepEqual(manager.list(), []);
  assert.equal(calls[1], "Watch 1 completed (exit 0).\n│ done\n│ \n│ next");
});

test("recurring checks deduplicate rising edges, rearm and deduplicate errors", async t => {
  const samples: ExecResult[] = [
    { stdout: '{"triggered":true,"key":"x","message":"hi"}', stderr: "", code: 0 },
    { stdout: '{"triggered":true,"key":"x"}', stderr: "", code: 0 },
    { stdout: '{"triggered":false,"key":"x"}', stderr: "", code: 0 },
    { stdout: '{"triggered":true,"key":"x"}', stderr: "", code: 0 },
    { stdout: "bad", stderr: "", code: 0 }, { stdout: "bad", stderr: "", code: 0 },
  ];
  const messages: string[] = [];
  const manager = new WatchManager(async () => samples.shift() ?? { stdout: "{}", stderr: "", code: 0 }, m => messages.push(m));
  const w = manager.start({ command: ["check"], everyMs: 1000 });
  t.after(() => manager.shutdown());
  try {
    await new Promise(r => setTimeout(r, 4200));
    assert.equal(messages.filter(m => m.includes("triggered")).length, 2);
    assert.equal(messages.filter(m => m.includes("monitor error")).length, 1);
    assert.match(messages[0], /^Watch 1 triggered\n│ hi\n│ \{"triggered":true,"key":"x","message":"hi"\}$/);
    assert.match(messages[1], /^Watch 1 triggered\n│ \{"triggered":true,"key":"x"\}$/);
    assert.match(messages[2], /^Watch 1 monitor error\n│ /);
    assert.ok(messages.every(m => !m.includes("<untrusted")));
  } finally { manager.stop(w.id); }
});

test("handles multiple keyed samples independently and bounds embedded output", async t => {
  const messages: string[] = [];
  const manager = new WatchManager(async () => ({ stdout: JSON.stringify([
    { triggered: true, key: "one", message: "first" }, { triggered: true, key: "two", message: "second" },
  ]), stderr: "", code: 0 }), m => messages.push(m));
  const watch = manager.start({ command: ["check"], everyMs: 1000 });
  t.after(() => manager.shutdown());
  await tick();
  manager.stop(watch.id);
  assert.equal(messages.length, 2);
  assert.match(messages[0], /^Watch 1 triggered\n│ first\n│ /);
  assert.ok(messages.every(m => !m.includes("<untrusted")));
});

test("one-shot rejection reports once and removes the watch", async () => {
  const messages: string[] = [];
  const manager = new WatchManager(async () => { throw new Error("spawn failed"); }, m => messages.push(m));
  const w = manager.start({ command: ["missing"] });
  await tick();
  assert.deepEqual(manager.list(), []);
  assert.equal(messages.filter(m => m.includes("monitor error")).length, 1);
});

test("parses full recurring JSON and rejects non-string optional fields", async t => {
  const large = JSON.stringify({ triggered: false, padding: "x".repeat(5000) });
  const results: ExecResult[] = [
    { stdout: large, stderr: "", code: 0 },
    { stdout: '{"triggered":true,"key":3}', stderr: "", code: 0 },
  ];
  const messages: string[] = [];
  const manager = new WatchManager(async () => results.shift()!, m => messages.push(m));
  const w = manager.start({ command: ["check"], everyMs: 1000 });
  t.after(() => manager.shutdown());
  try {
    await new Promise(r => setTimeout(r, 1100));
    assert.match(messages[0], /^Watch 1 monitor error\n│ /);
    assert.ok(!messages[0].includes("<untrusted"));
  } finally { manager.stop(w.id); }
});

test("a timed-out check is aborted and reported as a monitor error", async t => {
  const messages: string[] = []; let receivedSignal!: AbortSignal;
  const manager = new WatchManager(async (_cmd, signal) => {
    receivedSignal = signal;
    return new Promise((_resolve, reject) => signal.addEventListener("abort", () => reject(new Error("aborted")), { once: true }));
  }, m => messages.push(m));
  const w = manager.start({ command: ["check"], everyMs: 1000, timeoutMs: 15 });
  t.after(() => manager.shutdown());
  try {
    await new Promise(r => setTimeout(r, 30));
    assert.equal(receivedSignal.aborted, true);
    assert.match(messages[0], /timed out/i);
  } finally { manager.stop(w.id); }
});

test("shutdown aborts watches and suppresses late notifications", async () => {
  let resolve!: (r: ExecResult) => void; const messages: string[] = [];
  const manager = new WatchManager(() => new Promise(r => { resolve = r; }), m => messages.push(m));
  manager.start({ command: ["sleep"] }); manager.shutdown();
  resolve({ stdout: "late", stderr: "", code: 0 }); await tick();
  assert.deepEqual(messages, []);
});
