import { useCallback, useEffect, useState } from "react";
import * as api from "./api.js";
import { currentMonth, formatClockTime, formatINRWhole, formatMonth } from "./format.js";
import Transactions from "./components/Transactions.jsx";
import Insights from "./components/Insights.jsx";
import AddTransaction from "./components/AddTransaction.jsx";
import Recurring from "./components/Recurring.jsx";
import YuLife from "./components/YuLife.jsx";
import Splitwise from "./components/Splitwise.jsx";
import ErrorBoundary from "./components/ErrorBoundary.jsx";
import SplitModal from "./components/SplitModal.jsx";
import ReceivablesModal from "./components/ReceivablesModal.jsx";

export default function App() {
  const [month, setMonth] = useState(currentMonth());
  const [tab, setTab] = useState("transactions");
  const [transactions, setTransactions] = useState([]);
  const [categories, setCategories] = useState([]);
  const [merchants, setMerchants] = useState([]);
  const [instruments, setInstruments] = useState([]);
  const [recurring, setRecurring] = useState([]);
  const [stats, setStats] = useState(null);
  const [ledger, setLedger] = useState(null);   // what has moved the Splitwise position
  const [sheetOpen, setSheetOpen] = useState(false);
  const [editing, setEditing] = useState(null);   // the row being corrected
  const [splitting, setSplitting] = useState(null); // the row being split in Splitwise
  const [showReceivables, setShowReceivables] = useState(false);
  const [toast, setToast] = useState(null);
  const [pending, setPending] = useState([]);
  const [offline, setOffline] = useState(null);   // { snapshotAt } when unreachable
  const [syncing, setSyncing] = useState(false);  // a Splitwise import is in flight
  const [pricing, setPricing] = useState(false);   // a fund or stock price refresh is in flight
  // Set when the figure on the card came from the group app itself
  const [splitwiseFromApp, setSplitwiseFromApp] = useState(null);
  const [confirming, setConfirming] = useState(false);  // "still matches" in flight

  const showToast = (kind, text) => {
    setToast({ kind, text });
    setTimeout(() => setToast(null), 5000);
  };

  const refresh = useCallback(async () => {
    // allSettled, not all: with Promise.all a single endpoint the service worker
    // hadn't cached rejected the whole batch, so none of the setters ran and the
    // dashboard read zero everywhere while the banner still showed a snapshot
    // time. Each endpoint now stands or falls on its own.
    const results = await Promise.allSettled([
      api.getTransactions(month),
      api.getCategories(),
      api.getMerchants(),
      api.getInstruments(),
      api.getRecurring(),
      api.getStats(month),
      api.getSplitwiseLedger(),
    ]);
    const setters = [setTransactions, setCategories, setMerchants,
                     setInstruments, setRecurring, setStats, setLedger];
    results.forEach((result, i) => {
      // A rejected read leaves the previous value in place rather than blanking
      // it — stale data beats an empty screen, and the banner says it's stale.
      if (result.status === "fulfilled") setters[i](result.value);
    });

    const failures = results.filter((r) => r.status === "rejected").map((r) => r.reason);
    const unreachable = failures.filter((e) => e instanceof api.ServerUnreachable);
    if (unreachable.length) {
      // Expected whenever the Mac is asleep; the banner explains it and the
      // service worker has already served whatever snapshot it had.
      setOffline({ snapshotAt: api.getSnapshotAge() });
    } else {
      setOffline(api.getSnapshotAge() ? { snapshotAt: api.getSnapshotAge() } : null);
      const real = failures.find((e) => !(e instanceof api.ServerUnreachable));
      if (real) showToast("error", `Failed to load data: ${real.message}`);
    }
    setPending(await api.listPending());
  }, [month]);

  // The Splitwise app knows what everyone is owed, so the card shows its figure
  // rather than one kept here by hand. Deliberately outside the loader above:
  // it reaches past the Mac to the group app, so it must never hold up the
  // dashboard or blank it when that app is unreachable — the anchored figure
  // simply stays, which is what it was before this existed.
  const readSplitwiseFromApp = useCallback(async () => {
    try {
      const result = await api.refreshSplitwiseFromApp();
      setStats((current) => (current ? { ...current, splitwise: result.splitwise } : current));
      setSplitwiseFromApp({ at: Date.now(), position: result.splitwise });
    } catch (e) {
      // Unreachable app, or none configured: keep the figure already on screen
      setSplitwiseFromApp(null);
    }
  }, []);

  useEffect(() => {
    refresh();
    readSplitwiseFromApp();
  }, [refresh, readSplitwiseFromApp]);

  const createTxn = async (body) => {
    try {
      const result = await api.createTransaction(body);
      if (result.queued) {
        showToast("ok", "Saved on this phone — will sync when the server is reachable");
      } else if (result.transaction.possible_duplicate_of) {
        // Saved anyway: two identical spends close together are sometimes both real.
        showToast("error",
          `Saved — but bank SMS #${result.transaction.possible_duplicate_of} looks like ` +
          "the same payment. Delete one if it is.");
      }
      await refresh();
    } catch (e) {
      showToast("error", `Could not add: ${e.message}`);
      throw e;
    }
  };

  // Replay anything queued while the Mac was unreachable.
  const flush = useCallback(async (announce = false) => {
    const { synced, rejected } = await api.flushQueue();
    if (synced > 0) {
      showToast("ok", `Synced ${synced} queued ${synced === 1 ? "entry" : "entries"}`);
    } else if (announce && synced === 0) {
      showToast("error", "Still can't reach the server");
    }
    rejected.forEach((r) => showToast("error", `Entry rejected: ${r.reason}`));
    if (synced > 0 || rejected.length > 0) await refresh();
    else setPending(await api.listPending());
  }, [refresh]);

  const discardPending = async (item) => {
    if (!window.confirm(`Discard this queued entry (${formatINRWhole(item.amount)})?`)) return;
    await api.removePending(item.client_id);
    setPending(await api.listPending());
  };

  // Flush on open and whenever the app comes back to the foreground — the Mac
  // may have woken while the phone was in a pocket. Coming back also reloads,
  // because the phone's SMS relay adds rows while the app sits in the background
  // and flush() alone only reloads when it sent something itself.
  useEffect(() => {
    flush();
    const onVisible = () => {
      if (document.visibilityState === "visible") flush().then(refresh);
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("online", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("online", onVisible);
    };
  }, [flush, refresh]);

  const updateTxn = async (id, body) => {
    try {
      await api.patchTransaction(id, body);
      await refresh();
    } catch (e) {
      showToast("error", `Update failed: ${e.message}`);
      throw e;   // keep the edit form open so the change isn't lost
    }
  };

  const startEdit = (txn) => {
    setEditing(txn);
    setSheetOpen(true);
  };

  const closeSheet = () => {
    setSheetOpen(false);
    setEditing(null);
  };

  const deleteTxn = async (txn) => {
    const label = txn.counterparty || "this transaction";
    if (!window.confirm(`Delete ${label} (${formatINRWhole(txn.amount)})? This can't be undone.`)) {
      return;
    }
    try {
      await api.deleteTransaction(txn.id);
      await refresh();
      showToast("ok", "Transaction deleted");
    } catch (e) {
      showToast("error", `Delete failed: ${e.message}`);
    }
  };

  // The tracker can't see either pot, so each balance is anchored to a figure
  // typed in here and adjusted by later activity. Same flow for both, because
  // they behave identically — they just count different transactions.
  const anchorBalance = async (account = "bank") => {
    const yulifePot = account === "yulife";
    const current = yulifePot ? stats?.yulife_balance : stats?.balance;
    const name = yulifePot ? "YuLife balance" : "bank balance";
    const entered = window.prompt(
      current == null
        ? `What's your current ${name}?`
        : `Showing as ${formatINRWhole(current)}.\nEnter the real ${name}:`,
      current == null ? "" : String(Math.round(current))
    );
    if (entered === null) return;
    const value = Number(entered.replace(/[^0-9.-]/g, ""));
    if (!Number.isFinite(value)) {
      showToast("error", "That doesn't look like a number");
      return;
    }
    try {
      await api.setBalance({ balance: value, account });
      await refresh();
      showToast("ok", `${yulifePot ? "YuLife balance" : "Balance"} set to ${formatINRWhole(value)}`);
    } catch (e) {
      showToast("error", `Could not set balance: ${e.message}`);
    }
  };

  // Splits on individual transactions move this figure automatically; this is
  // the correction for when it drifts from what the app actually says. The sign
  // is the whole meaning of the number, so the prompt spells it out.
  const anchorSplitwise = async () => {
    const current = stats?.splitwise ?? 0;
    const entered = window.prompt(
      "Net Splitwise position, as the app shows it now.\n\n" +
        "Positive if you are owed money (e.g. 2400)\n" +
        "Negative if you owe money (e.g. -800)",
      String(Math.round(current))
    );
    if (entered === null) return;
    const value = Number(entered.replace(/[^0-9.-]/g, ""));
    if (!Number.isFinite(value)) {
      showToast("error", "That doesn't look like a number");
      return;
    }
    try {
      await api.setSplitwise({ amount: value });
      await refresh();
      // Entered by hand on purpose, so don't go and ask the app again until the
      // next load: this is the way to record a split with someone outside it.
      setSplitwiseFromApp(null);
      showToast("ok", "Splitwise position updated");
    } catch (e) {
      showToast("error", `Could not update: ${e.message}`);
    }
  };

  // Clear the whole review strip in one go. Sends the ids on screen rather than
  // asking the server for "everything unreviewed": the list is month-scoped, and
  // accepting rows you were never shown is not what the button says.
  const acceptAll = async (ids) => {
    if (!ids.length) return;
    const ok = window.confirm(
      `Accept ${ids.length} ${ids.length === 1 ? "entry" : "entries"}?\n\n` +
        "They'll start counting toward your balance and charts. There's no undo " +
        "from here — you'd have to correct or delete them one by one."
    );
    if (!ok) return;
    try {
      const { confirmed } = await api.confirmTransactions(ids);
      await refresh();
      showToast("ok", `Accepted ${confirmed} ${confirmed === 1 ? "entry" : "entries"}`);
    } catch (e) {
      showToast("error", `Could not accept: ${e.message}`);
    }
  };

  // Cross-verifying against the Splitwise app usually ends with the tracker
  // already right, and the only way to record that was retyping the same number.
  // This says "checked, unchanged": the server re-anchors at the figure it works
  // out for itself, so nothing can shift between the page loading and the press.
  const confirmSplitwiseUnchanged = async () => {
    setConfirming(true);
    try {
      let result;
      try {
        result = await api.confirmSplitwise();
      } catch (e) {
        // 409: splits are waiting for a ✓ and would be stranded behind the new
        // anchor. The server writes the warning, because it knows the count.
        if (!(e instanceof api.RequestRejected) || e.status !== 409) throw e;
        if (!window.confirm(e.message)) return;
        result = await api.confirmSplitwise(true);
      }
      await refresh();
      // Names the figure it locked in, so a mis-press doesn't pass unnoticed.
      showToast("ok", `Marked as checked at ${formatINRWhole(Math.abs(result.splitwise))}`);
    } catch (e) {
      showToast("error", `Could not mark it checked: ${e.message}`);
    } finally {
      setConfirming(false);
    }
  };

  // Import splits from the group app now, rather than waiting for the poll. The
  // whole point of the button is the first run and the moment after you add
  // something in the app — both times you want it immediately, not in ten
  // minutes. Idempotent, so pressing it twice costs nothing.
  const syncSplitwise = async () => {
    setSyncing(true);
    try {
      const result = await api.syncSplitwise();
      await refresh();
      // The import moves what the app says you're owed, so take that figure again
      await readSplitwiseFromApp();
      const added = result.created + result.updated;
      showToast(
        "ok",
        added
          ? `Imported ${result.created} new, updated ${result.updated}` +
              (result.flagged ? ` · ${result.flagged} to check` : "")
          : "Nothing new in the Splitwise app"
      );
    } catch (e) {
      showToast("error", `Could not sync: ${e.message}`);
    } finally {
      setSyncing(false);
    }
  };

  // Marking an investment type to market. Same shape as anchoring the bank
  // balance: a figure that can only come from outside, typed in when you look
  // it up. Investments are the one place the tracker can't derive the truth.
  const updateInvestmentValue = async (category, current, invested, instrument = null) => {
    const what = instrument || category;
    const entered = window.prompt(
      `What is your ${what} worth right now?\n\n` +
        `Put in so far: ${formatINRWhole(invested)}\n` +
        (current == null
          ? "Read it off your statement or fund app."
          : `Currently showing: ${formatINRWhole(current)}`),
      current == null ? String(Math.round(invested)) : String(Math.round(current))
    );
    if (entered === null) return;
    const value = Number(entered.replace(/[^0-9.-]/g, ""));
    if (!Number.isFinite(value)) {
      showToast("error", "That doesn't look like a number");
      return;
    }
    try {
      await api.setInvestmentValue({ category, value, instrument });
      await refresh();
      showToast("ok", `${what} valued at ${formatINRWhole(value)}`);
    } catch (e) {
      showToast("error", `Could not save value: ${e.message}`);
    }
  };

  // Mutual-fund values come from the funds' public daily prices, refreshed weekly
  // by the server. This is the "do it now" button.
  const syncFundPrices = async () => {
    setPricing(true);
    try {
      const result = await api.syncFundPrices();
      await refresh();
      const priced = result.funds.length;
      const left = result.unresolved.length;
      showToast(
        left || result.errors.length ? "error" : "ok",
        `Priced ${priced} fund${priced === 1 ? "" : "s"}` +
          (left ? ` · ${left} need a scheme code` : "") +
          (result.errors.length ? ` · ${result.errors.length} failed` : "")
      );
    } catch (e) {
      showToast("error", `Could not update prices: ${e.message}`);
    } finally {
      setPricing(false);
    }
  };

  // The same for share prices: weekly on the server, and this is "do it now".
  const syncStockPrices = async () => {
    setPricing(true);
    try {
      const result = await api.syncStockPrices();
      await refresh();
      const priced = result.stocks.length;
      const left = result.unresolved.length + result.needs_quantity.length;
      showToast(
        left || result.errors.length ? "error" : "ok",
        `Priced ${priced} stock${priced === 1 ? "" : "s"}` +
          (left ? ` · ${left} need attention` : "") +
          (result.errors.length ? ` · ${result.errors.length} failed` : "")
      );
    } catch (e) {
      showToast("error", `Could not update prices: ${e.message}`);
    } finally {
      setPricing(false);
    }
  };

  // A stock the symbol search couldn't place with certainty: ask for the symbol.
  const fixSymbol = async (instrument) => {
    const entered = window.prompt(
      `Enter the NSE symbol for ${instrument}, for example POWERGRID`,
      ""
    );
    if (entered === null || entered.trim() === "") return;
    try {
      await api.setStockSymbol({ instrument, symbol: entered.trim() });
      await refresh();
      showToast("ok", `${instrument}: symbol saved`);
    } catch (e) {
      showToast("error", `Could not save: ${e.message}`);
    }
  };

  // Correct what the prices are worked out from: the exact units held (read off
  // Groww) or, for a fund the search couldn't place, its scheme code.
  const fixFund = async (instrument, units) => {
    const what = units == null ? "scheme code" : "exact units";
    const entered = window.prompt(
      units == null
        ? `Enter the public scheme code for ${instrument}.\n\nFind it at mfapi.in (search the fund name).`
        : `How many units of ${instrument} do you hold?\n\n` +
            `Read it off Groww. Leave blank to go back to estimating.\n` +
            `Currently: ${units ? units.toFixed(3) : "estimated"}`,
      ""
    );
    if (entered === null) return;
    const body = { instrument };
    const number = Number(entered.replace(/[^0-9.]/g, ""));
    if (units == null) {
      if (!Number.isInteger(number) || number <= 0) {
        showToast("error", "That doesn't look like a scheme code");
        return;
      }
      body.scheme_code = number;
    } else if (entered.trim() === "") {
      body.clear_units = true;
    } else if (Number.isFinite(number) && number > 0) {
      body.units = number;
    } else {
      showToast("error", "That doesn't look like a number");
      return;
    }
    try {
      await api.setFundScheme(body);
      await refresh();
      showToast("ok", `${instrument}: ${what} saved`);
    } catch (e) {
      showToast("error", `Could not save: ${e.message}`);
    }
  };

  const saveRecurring = async (template) => {
    try {
      await api.saveRecurring(template);
      await refresh();
    } catch (e) {
      showToast("error", `Could not save template: ${e.message}`);
    }
  };

  const removeRecurring = async (id) => {
    try {
      await api.deleteRecurring(id);
      await refresh();
    } catch (e) {
      showToast("error", `Could not delete template: ${e.message}`);
    }
  };

  const investmentTypes = stats?.investments?.by_type ?? [];
  const investmentValue = stats?.investments?.portfolio_value ?? null;
  const investmentGain = stats?.investments?.portfolio_gain ?? null;

  // The card is an aggregate but a valuation is per type, so with one type there
  // is nothing to disambiguate — ask straight away. With several, send them to
  // the table in Insights where each type has its own figure and its own link.
  const valueInvestments = () => {
    if (investmentTypes.length === 1) {
      const only = investmentTypes[0];
      updateInvestmentValue(only.type, only.value, only.invested);
      return;
    }
    setTab("insights");
    setTimeout(() => {
      document.getElementById("investments-card")?.scrollIntoView({ block: "start" });
    }, 50);
  };

  const months = stats?.months?.length ? stats.months : [];
  const monthOptions = months.includes(month) ? months : [month, ...months];
  const pendingThisMonth = pending.filter((p) => (p.txn_date ?? "").startsWith(month));
  const serverSummary = stats?.summary ?? { income: 0, expense: 0, investment: 0, net: 0 };

  // Queued entries count: they were recorded, they just haven't reached the Mac.
  // Every rule below mirrors the server's — the investment and YuLife category
  // lists both come from it — because the same entry has to produce the same
  // figures before and after it syncs.
  const investmentCats = new Set(stats?.investment_categories ?? []);
  const yulifeCats = new Set(stats?.yulife_categories ?? []);
  const atSourceCats = new Set(stats?.at_source_categories ?? []);
  const settlementCats = new Set(stats?.settlement_categories ?? []);
  const isInvestment = (p) => investmentCats.has(p.category);
  // Lent, or paid on someone's behalf: out of spending, counted as owed to you.
  // Only from the start date, exactly as the server's _receivable_predicate.
  const receivableCats = new Set(stats?.receivable_categories ?? []);
  const receivableSince = stats?.receivable_since ?? null;
  const isReceivable = (p) =>
    receivableCats.has(p.category) && (!receivableSince || (p.txn_date ?? "") >= receivableSince);
  const isMoved = (p) => isInvestment(p) || isReceivable(p);
  // A debit lends, a credit is the repayment — by the full amount.
  const receivableDelta = (rows) =>
    rows.reduce((total, p) => total + (p.direction === "debit" ? p.amount : -p.amount), 0);
  const isYulife = (p) => yulifeCats.has(p.category);
  // Deducted at source: never passed through an account, so it stays out of the
  // monthly cards and the balance entirely — matching `handled` on the server.
  const isAtSource = (p) => p.direction === "debit" && atSourceCats.has(p.category);
  // What actually counts as yours; the rest of the amount is owed either way.
  // A settlement category means none of it was — it's cancelling a debt, which
  // the server stores as a zero share. Mirrored here so a queued settlement
  // doesn't read as income until it syncs.
  const share = (p) =>
    settlementCats.has(p.category) ? 0 : p.own_share ?? p.amount;
  const sum = (rows) => rows.reduce((total, p) => total + share(p), 0);
  const handledRows = pendingThisMonth.filter((p) => !isAtSource(p));
  const bankRows = handledRows.filter((p) => !isYulife(p));

  const pendingIncome = sum(handledRows.filter((p) => p.direction === "credit" && !isMoved(p)));
  const pendingExpense = sum(handledRows.filter((p) => p.direction === "debit" && !isMoved(p)));
  const pendingLent = receivableDelta(handledRows.filter(isReceivable));
  const pendingInvestment = sum(handledRows.filter((p) => p.direction === "debit" && isInvestment(p)));

  // A balance moves by the full amount, split or not: a split changes who owes
  // whom, not what left the account. YuLife rows move only the YuLife pot.
  const movement = (rows) =>
    rows.reduce((total, p) => total + (p.direction === "credit" ? p.amount : -p.amount), 0);
  const pendingBankMovement = movement(bankRows);
  const pendingYulifeMovement = movement(handledRows.filter(isYulife));
  // Spans both pots: spending YuLife credit on a shared meal still leaves
  // someone owing real money.
  const pendingSplitwise = handledRows.reduce(
    (total, p) =>
      total + (p.direction === "credit" ? share(p) - p.amount : p.amount - share(p)),
    0
  );

  const summary = {
    income: serverSummary.income + pendingIncome,
    expense: serverSummary.expense + pendingExpense,
    investment: (serverSummary.investment ?? 0) + pendingInvestment,
    lent: (serverSummary.lent ?? 0) + pendingLent,
    net: serverSummary.net + pendingIncome - pendingExpense - pendingInvestment - pendingLent,
  };
  const balance = stats?.balance == null ? null : stats.balance + pendingBankMovement;
  const yulifeBalance =
    stats?.yulife_balance == null ? null : stats.yulife_balance + pendingYulifeMovement;
  const splitwise = (stats?.splitwise ?? 0) + pendingSplitwise;
  // Spendable position: what's in the bank, adjusted for what's owed either way.
  // Investments are excluded — that money isn't available today. So is YuLife:
  // real money, but not in the account.
  // Queued rows from any month still change what you're owed.
  const toGetBack =
    (stats?.to_get_back ?? 0) + receivableDelta(pending.filter((p) => !isAtSource(p) && isReceivable(p)));
  const showReceivableCards = receivableCats.size > 0;
  // Money lent or owed back is still yours, so it counts here too.
  const netBalance = balance == null ? null : balance + splitwise + toGetBack;
  const pendingHint = pendingThisMonth.length
    ? `+${pendingThisMonth.length} pending`
    : null;

  return (
    <div className="app">
      <header className="topbar">
        <h1>
          ₹ Finance Tracker
          <span className="subtitle">manual entry</span>
        </h1>
        <div className="controls">
          <select
            className="month-picker"
            value={month}
            onChange={(e) => setMonth(e.target.value)}
            aria-label="Month"
          >
            {monthOptions.map((m) => (
              <option key={m} value={m}>
                {formatMonth(m)}
              </option>
            ))}
          </select>
          {/* Only when the import is actually set up — no button for a feature
              this install doesn't have. Labelled short: this is the third
              control in a header that has to fit a 375px phone. */}
          {ledger?.sync?.configured && (
            <button className="export-btn" onClick={syncSplitwise} disabled={syncing}>
              {syncing ? "Syncing…" : "Sync"}
            </button>
          )}
          <a className="export-btn" href="/api/export.csv" download>
            Export CSV
          </a>
        </div>
      </header>

      {(offline || pending.length > 0) && (
        <div className={`offline-banner ${offline ? "stale" : "syncing"}`}>
          <span className="offline-text">
            {offline ? (
              <>
                <strong>Server unreachable.</strong>{" "}
                {offline.snapshotAt
                  ? `Showing data from ${formatClockTime(offline.snapshotAt)}.`
                  : "No saved data to show yet."}
              </>
            ) : (
              <strong>Waiting to sync.</strong>
            )}{" "}
            {pending.length > 0 &&
              `${pending.length} ${pending.length === 1 ? "entry" : "entries"} saved on this phone.`}
          </span>
          <button className="retry-btn" onClick={() => flush(true)}>
            Retry now
          </button>
        </div>
      )}

      {/* Carried across months, unlike the monthly figures below. */}
      <section className="cards carry-cards">
        <div className="card balance-card">
          <div className="card-label">Current balance</div>
          {balance == null ? (
            <button className="set-balance-btn" onClick={() => anchorBalance()}>
              Set your balance
            </button>
          ) : (
            <>
              <div className={`card-value ${balance >= 0 ? "credit" : "debit"}`}>
                {formatINRWhole(balance)}
              </div>
              <button className="link-btn" onClick={() => anchorBalance()}>
                update
              </button>
            </>
          )}
        </div>
        <div className="card">
          <div className="card-label">Splitwise</div>
          {/* The sign carries the meaning, so it's spelled out rather than shown raw. */}
          <div className={`card-value ${splitwise >= 0 ? "credit" : "debit"}`}>
            {formatINRWhole(Math.abs(splitwise))}
          </div>
          <div className="card-sub">
            {splitwise === 0 ? "all settled" : splitwise > 0 ? "owed to you" : "you owe"}
            {splitwiseFromApp && <span className="card-note"> · from the app</span>}
          </div>
          <div className="card-links">
            <button className="link-btn" onClick={anchorSplitwise}>
              update
            </button>
            {ledger?.sync?.configured && (
              <button className="link-btn" onClick={syncSplitwise} disabled={syncing}>
                {syncing ? "syncing…" : "sync now"}
              </button>
            )}
          </div>
        </div>
        {showReceivableCards && (
          <div className="card">
            <div className="card-label">To get back</div>
            <div className="card-value credit">{formatINRWhole(toGetBack)}</div>
            <div className="card-sub">lent and paid on others' behalf</div>
            <button className="link-btn" onClick={() => setShowReceivables(true)}>
              see list
            </button>
          </div>
        )}
        <div className="card headline-card">
          <div className="card-label">Net balance</div>
          {netBalance == null ? (
            <div className="card-value muted-value">—</div>
          ) : (
            <div className={`card-value ${netBalance >= 0 ? "credit" : "debit"}`}>
              {formatINRWhole(netBalance)}
            </div>
          )}
          <div className="card-sub">
            {showReceivableCards ? "bank + Splitwise + to get back" : "bank + Splitwise"}
          </div>
        </div>
        <div className="card">
          <div className="card-label">Total invested</div>
          {/* Stays cost basis — what actually left the account. What it's worth
              is a separate figure, because only you can look that one up. */}
          <div className="card-value invested">{formatINRWhole(stats?.total_invested ?? 0)}</div>
          {investmentValue != null && (
            <div className="card-sub">
              worth {formatINRWhole(investmentValue)}
              {investmentGain != null && (
                <span className={investmentGain >= 0 ? "credit" : "debit"}>
                  {" "}
                  {investmentGain >= 0 ? "+" : "−"}
                  {formatINRWhole(Math.abs(investmentGain))}
                </span>
              )}
            </div>
          )}
          {investmentTypes.length > 0 && (
            <button className="link-btn" onClick={valueInvestments}>
              {investmentValue == null ? "set value" : "update"}
            </button>
          )}
        </div>
      </section>

      <section className="cards month-cards">
        <div className="card">
          <div className="card-label">Income</div>
          <div className="card-value credit">{formatINRWhole(summary.income)}</div>
        </div>
        <div className="card">
          <div className="card-label">Expenses</div>
          <div className="card-value debit">{formatINRWhole(summary.expense)}</div>
        </div>
        <div className="card">
          <div className="card-label">Net</div>
          <div className={`card-value ${summary.net >= 0 ? "credit" : "debit"}`}>
            {formatINRWhole(summary.net)}
          </div>
          {pendingHint && <div className="card-pending">{pendingHint}</div>}
        </div>
        <div className="card">
          <div className="card-label">Investments</div>
          <div className="card-value invested">{formatINRWhole(summary.investment)}</div>
        </div>
        {showReceivableCards && (
          <div className="card">
            <div className="card-label">Lent out</div>
            <div className="card-value">{formatINRWhole(summary.lent)}</div>
            <div className="card-sub">not counted as spending</div>
          </div>
        )}
      </section>

      <nav className="tabs">
        <button
          className={tab === "transactions" ? "tab active" : "tab"}
          onClick={() => setTab("transactions")}
        >
          Transactions
        </button>
        <button
          className={tab === "insights" ? "tab active" : "tab"}
          onClick={() => setTab("insights")}
        >
          Insights
        </button>
        <button
          className={tab === "recurring" ? "tab active" : "tab"}
          onClick={() => setTab("recurring")}
        >
          Recurring
        </button>
        <button
          className={tab === "splitwise" ? "tab active" : "tab"}
          onClick={() => setTab("splitwise")}
        >
          Splitwise
        </button>
        {/* Only for someone who has a YuLife pot: config yulife_categories set to
            [] (a second person's tracker) hides the tab. */}
        {(stats?.yulife_categories?.length > 0 || tab === "yulife") && (
          <button
            className={tab === "yulife" ? "tab active" : "tab"}
            onClick={() => setTab("yulife")}
          >
            YuLife
          </button>
        )}
      </nav>

      {/* Rendered outside the tab blocks so a row edited from the YuLife or
          Splitwise tab still has a form to appear in. */}
      {(tab === "transactions" || editing) && (
        <AddTransaction
          categories={categories}
          merchants={merchants}
          instruments={instruments}
          recurring={recurring}
          investmentCategories={stats?.investment_categories ?? []}
          unitCategories={stats?.unit_categories ?? []}
          atSourceCategories={stats?.at_source_categories ?? []}
          settlementCategories={stats?.settlement_categories ?? []}
          open={sheetOpen}
          onClose={closeSheet}
          onCreate={createTxn}
          editing={editing}
          onUpdate={updateTxn}
        />
      )}

      {showReceivables && (
        <ReceivablesModal
          ledger={stats?.receivables}
          total={toGetBack}
          onClose={() => setShowReceivables(false)}
        />
      )}

      {splitting && (
        <SplitModal
          txn={splitting}
          onClose={() => setSplitting(null)}
          onDone={({ group }) => {
            setSplitting(null);
            showToast("ok", `Added to ${group} in Splitwise`);
            refresh();
            readSplitwiseFromApp();
          }}
        />
      )}

      <ErrorBoundary key={tab}>
      {tab === "transactions" && (
        <>
          <Transactions
            transactions={transactions}
            pending={pendingThisMonth}
            categories={categories}
            onUpdate={updateTxn}
            onAcceptAll={acceptAll}
            onEdit={startEdit}
            onSplit={ledger?.sync?.configured ? setSplitting : undefined}
            onDelete={deleteTxn}
            onDiscardPending={discardPending}
          />
        </>
      )}
      {tab === "insights" && (
        <Insights
          stats={stats}
          onValueInvestment={updateInvestmentValue}
          onSyncPrices={syncFundPrices}
          onSyncStocks={syncStockPrices}
          onFixSymbol={fixSymbol}
          pricing={pricing}
          onFixFund={fixFund}
        />
      )}
      {tab === "recurring" && (
        <Recurring
          recurring={recurring}
          categories={categories}
          atSourceCategories={stats?.at_source_categories ?? []}
          onSave={saveRecurring}
          onDelete={removeRecurring}
        />
      )}
      {tab === "splitwise" && (
        <Splitwise
          ledger={ledger}
          onAnchor={anchorSplitwise}
          onConfirm={confirmSplitwiseUnchanged}
          confirming={confirming}
          onSync={syncSplitwise}
          syncing={syncing}
          onUpdate={updateTxn}
          onEdit={startEdit}
          onDelete={deleteTxn}
        />
      )}
      {tab === "yulife" && (
        <YuLife
          stats={stats && { ...stats, yulife_balance: yulifeBalance }}
          transactions={transactions}
          categories={categories}
          onUpdate={updateTxn}
          onEdit={startEdit}
          onDelete={deleteTxn}
          onAnchor={() => anchorBalance("yulife")}
        />
      )}
      </ErrorBoundary>

      {/* Dims the page behind the edit form so a correction reads as a distinct
          task, rather than the panel above the list quietly changing. */}
      {editing && <div className="sheet-backdrop" onClick={closeSheet} />}

      {/* Phone-only: opens the entry sheet within thumb reach. */}
      <button
        className="fab"
        onClick={() => {
          setTab("transactions");
          setSheetOpen(true);
        }}
        aria-label="Add transaction"
      >
        +
      </button>

      {toast && <div className={`toast ${toast.kind}`}>{toast.text}</div>}
    </div>
  );
}
