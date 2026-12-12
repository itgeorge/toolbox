export interface CheckSample {
  triggered: boolean;
  key: string;
  message: string;
}

export interface CodexWindow {
  remainingPercent: number;
  resetAt: number;
}

export interface CodexUsage {
  session: CodexWindow;
  weekly: CodexWindow;
}

interface CodexUsageOptions {
  getToken: () => Promise<string | undefined>;
  fetch?: typeof globalThis.fetch;
}

interface UsageResponse {
  rate_limit?: {
    primary_window?: unknown;
    secondary_window?: unknown;
  };
}

const USAGE_URL = "https://chatgpt.com/backend-api/wham/usage";
const SESSION_SECONDS = 18_000;
const WEEKLY_SECONDS = 604_800;

export function createCodexCheck(options: CodexUsageOptions & {
  sessionPercent?: number;
  weeklyPercent?: number;
}): (signal: AbortSignal) => Promise<CheckSample[]> {
  const { sessionPercent, weeklyPercent } = options;
  if (sessionPercent === undefined && weeklyPercent === undefined) {
    throw new Error("At least one Codex usage threshold must be enabled");
  }
  for (const threshold of [sessionPercent, weeklyPercent]) {
    if (threshold !== undefined && (!Number.isFinite(threshold) || threshold < 0 || threshold > 100)) {
      throw new Error("Codex usage thresholds must be finite percentages from 0 to 100");
    }
  }

  return async (signal: AbortSignal): Promise<CheckSample[]> => {
    const windows = await fetchUsage(options, signal);
    const samples: CheckSample[] = [];
    if (sessionPercent !== undefined) {
      samples.push(makeSample(windows, "session", SESSION_SECONDS, sessionPercent));
    }
    if (weeklyPercent !== undefined) {
      samples.push(makeSample(windows, "weekly", WEEKLY_SECONDS, weeklyPercent));
    }
    return samples;
  };
}

export async function readCodexUsage(options: CodexUsageOptions, signal: AbortSignal): Promise<CodexUsage> {
  const windows = await fetchUsage(options, signal);
  return {
    session: readWindow(windows, "session", SESSION_SECONDS),
    weekly: readWindow(windows, "weekly", WEEKLY_SECONDS),
  };
}

async function fetchUsage(options: CodexUsageOptions, signal: AbortSignal): Promise<UsageResponse["rate_limit"]> {
  signal.throwIfAborted();
  const token = await options.getToken();
  signal.throwIfAborted();
  if (!token) throw new Error("Codex usage monitoring error: no access token available");
  const accountId = getAccountId(token);

  let response: Response;
  try {
    response = await (options.fetch ?? globalThis.fetch)(USAGE_URL, {
      method: "GET",
      headers: {
        Authorization: `Bearer ${token}`,
        "ChatGPT-Account-Id": accountId,
        Accept: "application/json",
      },
      signal,
      redirect: "error",
    });
  } catch {
    throw new Error(signal.aborted
      ? "Codex usage check aborted"
      : "Codex usage monitoring error: request failed");
  }
  if (!response.ok) throw new Error(`Codex usage monitoring error: HTTP ${response.status}`);

  let payload: UsageResponse;
  try {
    payload = await response.json() as UsageResponse;
  } catch {
    throw new Error("Codex usage monitoring error: invalid JSON response");
  }
  return payload?.rate_limit;
}

function getAccountId(token: string): string {
  try {
    const payload = token.split(".")[1];
    if (!payload) throw new Error();
    const decoded = JSON.parse(atob(payload.replace(/-/g, "+").replace(/_/g, "/")));
    const accountId = decoded?.["https://api.openai.com/auth"]?.chatgpt_account_id;
    if (typeof accountId !== "string" || accountId.length === 0) throw new Error();
    return accountId;
  } catch {
    throw new Error("Codex usage monitoring error: token has no account identifier");
  }
}

function readWindow(
  windows: UsageResponse["rate_limit"],
  kind: "session" | "weekly",
  duration: number,
): CodexWindow {
  const candidates = [windows?.primary_window, windows?.secondary_window];
  const matching = candidates.filter((candidate) =>
    isRecord(candidate) && candidate.limit_window_seconds === duration,
  );
  if (matching.length !== 1) {
    throw new Error(`Codex usage monitoring error: missing or mismatched ${kind} window`);
  }
  const value = matching[0] as Record<string, unknown>;
  const used = value.used_percent;
  const resetAt = value.reset_at;
  if (typeof used !== "number" || !Number.isFinite(used) || used < 0 || used > 100 ||
      typeof resetAt !== "number" || !Number.isFinite(resetAt) || !Number.isFinite(new Date(resetAt * 1000).getTime())) {
    throw new Error(`Codex usage monitoring error: malformed ${kind} window`);
  }
  return { remainingPercent: 100 - used, resetAt };
}

function makeSample(
  windows: UsageResponse["rate_limit"],
  kind: "session" | "weekly",
  duration: number,
  threshold: number,
): CheckSample {
  const { remainingPercent: remaining, resetAt } = readWindow(windows, kind, duration);
  const reset = new Date(resetAt * 1000).toISOString();
  return {
    triggered: remaining <= threshold,
    key: `codexusage:${kind}:${resetAt}`,
    message: `Codex ${kind} usage: ${formatPercent(remaining)}% remaining (threshold ${formatPercent(threshold)}%); resets ${reset}`,
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function formatPercent(value: number): string {
  return Number(value.toFixed(2)).toString();
}
