import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { readCodexUsage, type CodexUsage } from "./codex.js";

const STATUS_KEY = "codex-usage";
const REFRESH_MS = 60_000;
const TIMEOUT_MS = 10_000;

export function formatCodexStatus(usage: CodexUsage): string {
  const sessionReset = new Date(usage.session.resetAt * 1000);
  const weeklyReset = new Date(usage.weekly.resetAt * 1000);
  const time = (date: Date) => `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  const weekday = weeklyReset.toLocaleDateString("en-US", { weekday: "short" });
  const percent = (value: number) => Number(value.toFixed(2));
  return `Session: ${percent(usage.session.remainingPercent)}% left (resets ${time(sessionReset)}) | Weekly: ${percent(usage.weekly.remainingPercent)}% left (resets ${weekday} ${time(weeklyReset)})`;
}

export function registerCodexStatus(pi: ExtensionAPI): void {
  let started = false;
  let current: ExtensionContext | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let request: AbortController | undefined;

  const stop = () => {
    const previous = current;
    current = undefined;
    clearTimeout(timer);
    timer = undefined;
    request?.abort();
    request = undefined;
    previous?.ui.setStatus(STATUS_KEY, undefined);
  };

  const poll = async (ctx: ExtensionContext): Promise<void> => {
    const abort = new AbortController();
    request = abort;
    const timeout = setTimeout(() => abort.abort(), TIMEOUT_MS);
    let onAbort!: () => void;
    try {
      // Bound credential resolution and response parsing too, even if they ignore cancellation.
      const cancelled = new Promise<never>((_resolve, reject) => {
        onAbort = () => reject(new Error("Codex usage check aborted"));
        abort.signal.addEventListener("abort", onAbort, { once: true });
      });
      const usage = await Promise.race([
        readCodexUsage({ getToken: () => ctx.modelRegistry.getApiKeyForProvider("openai-codex") }, abort.signal),
        cancelled,
      ]);
      if (current === ctx && request === abort) ctx.ui.setStatus(STATUS_KEY, formatCodexStatus(usage));
    } catch {
      // No raw errors or account data in the footer, chat, or logs; don't leave stale percentages.
      if (current === ctx && request === abort) ctx.ui.setStatus(STATUS_KEY, "Codex usage unavailable");
    } finally {
      clearTimeout(timeout);
      abort.signal.removeEventListener("abort", onAbort);
      if (current === ctx && request === abort) {
        request = undefined;
        timer = setTimeout(() => { void poll(ctx); }, REFRESH_MS);
        timer.unref();
      }
    }
  };

  const update = (ctx: ExtensionContext, provider = ctx.model?.provider) => {
    if (!started || ctx.mode !== "tui" || provider !== "openai-codex") {
      stop();
      return;
    }
    if (current) return; // Keep one poller when switching between Codex models.
    current = ctx;
    ctx.ui.setStatus(STATUS_KEY, "Codex usage: loading…");
    void poll(ctx);
  };

  pi.on("session_start", (_event, ctx) => { started = true; update(ctx); });
  pi.on("model_select", (event, ctx) => update(ctx, event.model.provider));
  pi.on("session_shutdown", () => { started = false; stop(); });
}
