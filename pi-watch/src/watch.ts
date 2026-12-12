export interface CheckSample { triggered: boolean; key?: string; message?: string }
export interface WatchSpec { command: string[]; everyMs?: number; timeoutMs?: number; wake?: boolean; cwd?: string; label?: string; check?: (signal: AbortSignal) => Promise<CheckSample[]> }
export interface WatchRecord { id: number; spec: WatchSpec; state: "running" | "stopped"; lastError?: string }
export interface ExecResult { stdout: string; stderr: string; code: number | null; killed?: boolean; truncated?: boolean }
export type Execute = (command: string[], signal: AbortSignal, cwd?: string, timeoutMs?: number) => Promise<ExecResult>;
export type Notify = (message: string, wake: boolean) => void;

const OUTPUT_LIMIT = 4000;
const UNTRUSTED = (s: string) => s.slice(0, OUTPUT_LIMIT);
const markData = (s: string) => UNTRUSTED(s).split("\n").map(line => `│ ${line}`).join("\n");

export function parseCommandLine(input: string): string[] {
  const out: string[] = []; let value = "", quote = "", escaped = false, started = false;
  for (const ch of input) {
    if (escaped) { value += ch; escaped = false; started = true; continue; }
    if (ch === "\\" && quote !== "'") { escaped = true; started = true; continue; }
    if (quote) { if (ch === quote) quote = ""; else value += ch; started = true; continue; }
    if (ch === "'" || ch === '"') { quote = ch; started = true; continue; }
    if (/\s/.test(ch)) { if (started) { out.push(value); value = ""; started = false; } continue; }
    value += ch; started = true;
  }
  if (escaped || quote) throw new Error("Unclosed quote or escape in command");
  if (started) out.push(value);
  return out;
}

export class WatchManager {
  private watches = new Map<number, { record: WatchRecord; abort: AbortController; timer?: ReturnType<typeof setTimeout>; keys: Set<string>; errors: Set<string> }>();
  private nextId = 1;
  private closed = false;
  constructor(private execute: Execute, private notify: Notify) {}

  start(spec: WatchSpec): WatchRecord {
    if (this.closed) throw new Error("Watch manager is shut down");
    if (!spec.command.length && !spec.check) throw new Error("Command is required");
    if (spec.everyMs !== undefined && (!Number.isFinite(spec.everyMs) || spec.everyMs < 1000)) throw new Error("Interval must be at least 1s");
    const record: WatchRecord = { id: this.nextId++, spec, state: "running" };
    const item = { record, abort: new AbortController(), keys: new Set<string>(), errors: new Set<string>() };
    this.watches.set(record.id, item);
    void this.run(item);
    return record;
  }

  private async run(item: { record: WatchRecord; abort: AbortController; keys: Set<string>; errors: Set<string>; timer?: ReturnType<typeof setTimeout> }): Promise<void> {
    const { record, abort } = item;
    if (abort.signal.aborted || this.closed) return;
    const runAbort = new AbortController();
    const cancelRun = () => runAbort.abort();
    abort.signal.addEventListener("abort", cancelRun, { once: true });
    let timedOut = false;
    const timeoutMs = record.spec.timeoutMs ?? (record.spec.everyMs === undefined ? 24 * 60 * 60 * 1000 : 30_000);
    const timeout = setTimeout(() => { timedOut = true; runAbort.abort(); }, timeoutMs);
    try {
      const res = record.spec.check
        ? { stdout: JSON.stringify(await record.spec.check(runAbort.signal)), stderr: "", code: 0 }
        : await this.execute(record.spec.command, runAbort.signal, record.spec.cwd, timeoutMs);
      if (abort.signal.aborted || this.closed) return;
      if (timedOut) throw new Error(`check timed out after ${timeoutMs}ms`);
      if (res.killed || res.truncated) throw new Error(res.truncated ? "command output exceeded the buffer limit" : "command was killed");
      const raw = (res.stdout || res.stderr).trim();
      if (record.spec.everyMs === undefined) {
        this.notify(`Watch ${record.id} completed (exit ${res.code ?? "unknown"}).\n${markData(raw)}`, !!record.spec.wake);
        this.finish(item);
        return;
      }
      if (res.code !== 0) throw new Error(`exit ${res.code ?? "unknown"}: ${UNTRUSTED(raw)}`);
      const parsed = JSON.parse(raw) as CheckSample | CheckSample[];
      const samples = Array.isArray(parsed) ? parsed : [parsed];
      if (!samples.length) throw new Error("JSON must include a check sample");
      for (const sample of samples) {
        if (typeof sample?.triggered !== "boolean") throw new Error("JSON must include boolean triggered");
        if (sample.key !== undefined && typeof sample.key !== "string") throw new Error("JSON key must be a string");
        if (sample.message !== undefined && typeof sample.message !== "string") throw new Error("JSON message must be a string");
        const key = sample.key ?? "default";
        if (sample.triggered && !item.keys.has(key)) {
          item.keys.add(key);
          this.notify(`Watch ${record.id} triggered\n${sample.message ? `${markData(sample.message)}\n` : ""}${markData(raw)}`, !!record.spec.wake);
        } else if (!sample.triggered) item.keys.delete(key);
      }
      record.lastError = undefined;
    } catch (err) {
      if (!abort.signal.aborted && !this.closed) {
        const message = timedOut ? `check timed out after ${timeoutMs}ms` : err instanceof Error ? err.message : String(err);
        record.lastError = message;
        if (!item.errors.has(message)) { item.errors.add(message); this.notify(`Watch ${record.id} monitor error\n${markData(message)}`, !!record.spec.wake); }
        if (record.spec.everyMs === undefined) { this.finish(item); return; }
      }
    } finally {
      clearTimeout(timeout);
      abort.signal.removeEventListener("abort", cancelRun);
    }
    if (!abort.signal.aborted && !this.closed) item.timer = setTimeout(() => void this.run(item), record.spec.everyMs ?? 0);
  }

  private finish(item: { record: WatchRecord; abort: AbortController; timer?: ReturnType<typeof setTimeout> }): void {
    item.record.state = "stopped"; clearTimeout(item.timer); this.watches.delete(item.record.id);
  }
  list(): WatchRecord[] { return [...this.watches.values()].map(x => ({ ...x.record })); }
  stop(id: number): boolean {
    const item = this.watches.get(id); if (!item) return false;
    item.record.state = "stopped"; item.abort.abort(); clearTimeout(item.timer); this.watches.delete(id); return true;
  }
  shutdown(): void { this.closed = true; for (const id of this.watches.keys()) this.stop(id); }
}
