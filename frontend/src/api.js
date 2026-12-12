import * as offline from "./offline.js";

// A sleeping Mac doesn't refuse connections — it simply never answers, so a
// request would hang forever without this. Short enough that the UI stays
// responsive, long enough for a slow mobile link.
const TIMEOUT_MS = 5000;

// The Splitwise import walks every expense in the group app one request at a
// time (~10 s today, and it grows), so it gets far longer than a normal call.
// Cutting it off at 5 s reported "Mac unreachable" while the server was busily
// finishing the import.
const SLOW_TIMEOUT_MS = 60000;

/** The server was unreachable (asleep, off, Tailscale down) — safe to queue. */
export class ServerUnreachable extends Error {
  constructor(cause) {
    super("Server unreachable");
    this.name = "ServerUnreachable";
    this.cause = cause;
  }
}

/** The server answered and rejected the request — queueing would retry forever. */
export class RequestRejected extends Error {
  constructor(detail, status) {
    super(detail);
    this.name = "RequestRejected";
    this.status = status;
  }
}

// Set from the X-From-Cache header when the service worker serves a snapshot.
let lastServedFromCache = null;

export const getSnapshotAge = () => lastServedFromCache;

async function request(path, options = {}) {
  const { timeoutMs = TIMEOUT_MS, ...fetchOptions } = options;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let res;
  try {
    res = await fetch(`/api${path}`, { ...fetchOptions, signal: controller.signal });
  } catch (e) {
    // Network error or abort: nothing answered. Distinct from a rejection.
    throw new ServerUnreachable(e);
  } finally {
    clearTimeout(timer);
  }

  const cachedAt = res.headers.get("X-From-Cache");
  if (cachedAt) {
    lastServedFromCache = Number(cachedAt);
  } else if (options.method === undefined || options.method === "GET") {
    lastServedFromCache = null;   // a live read clears the stale marker
  }

  if (!res.ok) {
    let detail = `${res.status}`;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      /* non-JSON error body */
    }
    throw new RequestRejected(detail, res.status);
  }
  return res.status === 204 ? null : res.json();
}

const send = (path, method, body, timeoutMs) =>
  request(path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    timeoutMs,
  });

export const getTransactions = (month) =>
  request(`/transactions?month=${encodeURIComponent(month)}`);

export const patchTransaction = (id, body) => send(`/transactions/${id}`, "PATCH", body);

export const deleteTransaction = (id) => request(`/transactions/${id}`, { method: "DELETE" });

export const getMerchants = () => request("/merchants");

export const getInstruments = () => request("/instruments");

export const getRecurring = () => request("/recurring");

export const saveRecurring = (body) => send("/recurring", "POST", body);

export const deleteRecurring = (id) => request(`/recurring/${id}`, { method: "DELETE" });

export const getCategories = () => request("/categories");

export const setBalance = (body) => send("/balance", "POST", body);

export const setSplitwise = (body) => send("/splitwise", "POST", body);

export const getSplitwiseLedger = () => request("/splitwise/ledger");

// "I checked, and it still matches" — re-anchor at the figure the server works
// out for itself. `acknowledgeHeld` answers the 409 raised when splits are still
// waiting for a ✓ and would end up behind the new anchor.
export const confirmSplitwise = (acknowledgeHeld = false) =>
  send("/splitwise/confirm", "POST", { acknowledge_held: acknowledgeHeld });

// Not named get* on purpose: test_offline_cache scans api.js for getters and
// pins each to the service worker's cache list, and a POST doesn't belong there.
export const syncSplitwise = () => send("/splitwise/sync", "POST", {}, SLOW_TIMEOUT_MS);

// Named like the sync so test_offline_cache's _client_paths() doesn't read it as a
// dashboard GET: it writes (it anchors the figure it reads).
export const refreshSplitwiseFromApp = () => send("/splitwise/refresh", "POST", {}, SLOW_TIMEOUT_MS);

export const confirmTransactions = (ids) => send("/transactions/confirm", "POST", { ids });

// The Split window's groups and people. Read live from the group app, so it gets
// the slow timeout; never part of refresh(), and deliberately not cached offline.
export const getSplitwiseGroups = () => request("/splitwise/groups", { timeoutMs: SLOW_TIMEOUT_MS });

// Adds the payment to the group app as a split you paid; the row becomes that expense.
export const splitTransaction = (id, body) =>
  send(`/transactions/${id}/split`, "POST", body, SLOW_TIMEOUT_MS);

export const setInvestmentValue = (body) => send("/investments/value", "POST", body);

// Fund prices: the server walks every mutual fund's price history, so it gets the
// long timeout. Not named get* for the same reason as the Splitwise sync.
export const syncFundPrices = () =>
  send("/investments/nav-sync", "POST", {}, SLOW_TIMEOUT_MS);

// Share prices: same long timeout, and not named get* for the same reason.
export const syncStockPrices = () =>
  send("/investments/stock-sync", "POST", {}, SLOW_TIMEOUT_MS);

// Pin a stock to its exchange symbol (the server checks it has a price); re-prices.
export const setStockSymbol = (body) =>
  send("/investments/symbol", "POST", body, SLOW_TIMEOUT_MS);

// Pin a fund to its price scheme and/or give its exact units; re-prices on save.
export const setFundScheme = (body) =>
  send("/investments/scheme", "POST", body, SLOW_TIMEOUT_MS);

export const getStats = (month) => request(`/stats?month=${encodeURIComponent(month)}`);

// ---------------------------------------------------------------------------
// Creating transactions, with offline queueing
// ---------------------------------------------------------------------------

/**
 * Create a transaction, queueing it locally if the Mac can't be reached.
 *
 * The client_id travels with the entry and becomes the server's dedupe key, so
 * replaying a queued entry is a no-op if it actually landed the first time.
 * Returns { queued: true } when it went to the queue instead of the server.
 */
export async function createTransaction(body) {
  const payload = { client_id: crypto.randomUUID(), ...body };
  try {
    const created = await send("/transactions", "POST", payload);
    return { queued: false, transaction: created };
  } catch (e) {
    if (e instanceof ServerUnreachable && offline.isSupported()) {
      await offline.enqueue(payload);
      return { queued: true, transaction: payload };
    }
    throw e;   // a rejection is the user's problem to fix, not something to queue
  }
}

export const listPending = offline.listPending;
export const removePending = offline.removePending;

/**
 * Replay queued entries oldest-first, stopping at the first unreachable error so
 * ordering is preserved. Entries the server *rejects* are dropped from the queue
 * and reported — retrying an invalid entry forever helps nobody.
 *
 * Returns { synced, rejected, remaining }.
 */
export async function flushQueue() {
  if (!offline.isSupported()) return { synced: 0, rejected: [], remaining: 0 };
  const pending = await offline.listPending();
  let synced = 0;
  const rejected = [];

  for (const item of pending) {
    const { queued_at, attempts, last_error, ...payload } = item;
    try {
      await send("/transactions", "POST", payload);
      await offline.removePending(item.client_id);
      synced += 1;
    } catch (e) {
      if (e instanceof RequestRejected) {
        await offline.removePending(item.client_id);
        rejected.push({ item, reason: e.message });
        continue;
      }
      await offline.markAttempt(item.client_id, String(e.message ?? e));
      break;   // still unreachable — leave the rest queued in order
    }
  }
  return { synced, rejected, remaining: await offline.countPending() };
}
