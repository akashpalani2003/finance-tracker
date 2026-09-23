import { formatDay, formatINR, formatINRWhole, formatStamp } from "../format.js";
import { NoteInput } from "./Transactions.jsx";

/** What a row did to the position.
 *
 * The sign alone can't be labelled: a repayment and a friend covering you both
 * move the figure down, but only one of them means you now owe something. A
 * settlement is exactly own_share = 0, which is what tells them apart — the same
 * rule the transaction list uses to print "settled up". */
function Effect({ delta, share }) {
  if (delta === 0) {
    return <span className="muted">no effect</span>;
  }
  const label = share === 0 ? "settled up" : delta > 0 ? "owed to you" : "you owe";
  return (
    <span className={delta > 0 ? "credit" : "debit"}>
      {delta > 0 ? "+" : "−"}
      {formatINR(Math.abs(delta))}
      <span className="effect-line">{label}</span>
    </span>
  );
}

function Row({ t, onUpdate, onEdit, onDelete }) {
  return (
    <tr>
      <td className="date-cell" data-label="Date">{formatDay(t.txn_date)}</td>
      <td className="cp-cell" data-label="Merchant">
        {t.counterparty ?? <span className="muted">unknown</span>}
        {t.account === "yulife" && <span className="source-pill">yulife</span>}
      </td>
      <td className="right" data-label="Paid">{formatINR(t.amount)}</td>
      <td className="right" data-label="Your share">{formatINR(t.own_share)}</td>
      <td className="right amount" data-label="Effect"><Effect delta={t.delta} share={t.own_share} /></td>
      {/* What it was actually for. Editable here as in the transaction list —
          annotating a split is most of what you want while reconciling one. */}
      <td data-label="Note">
        <NoteInput txn={t} onUpdate={onUpdate} />
      </td>
      <td className="actions-cell">
        {onEdit && (
          <button className="icon-btn edit" onClick={() => onEdit(t)}
                  aria-label={`Edit ${t.counterparty ?? "transaction"}`} title="Edit">
            ✎
          </button>
        )}
        <button className="icon-btn danger" onClick={() => onDelete(t)}
                aria-label={`Delete ${t.counterparty ?? "transaction"}`} title="Delete">
          ✕
        </button>
      </td>
    </tr>
  );
}

/** What the import from the group Splitwise app has done, and a way to run it now.
 *
 * This exists mostly for the first day: the very first sync deliberately imports
 * nothing — it only records the moment it was switched on, so the app's existing
 * history (which overlaps what you already typed) isn't pulled in behind you.
 * Without a line saying so, a freshly configured import looks broken.
 */
/** "9:00 pm" from the stored "21:00", so the line reads the way you'd say it. */
function clockLabel(at) {
  const [h, m] = String(at).split(":").map(Number);
  if (!Number.isFinite(h) || !Number.isFinite(m)) return at;
  const when = new Date();
  when.setHours(h, m, 0, 0);
  return when.toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
}

function SyncLine({ sync, onSync, syncing }) {
  const { last_synced_at: last, last_error: error, floor, since, mode, at,
          review_all: reviewAll, counts } = sync;
  return (
    <div className="sync-line">
      <span>
        {error ? (
          <span className="debit">Last import failed: {error}</span>
        ) : last ? (
          <>
            Imported from the Splitwise app · last checked {formatStamp(last)}
            {counts?.created ? ` · ${counts.created} added` : ""}.{" "}
          </>
        ) : (
          <>Splits added from now on will be imported.{" "}</>
        )}
        <span className="muted">
          {since
            ? `Importing everything dated ${formatDay(since)} onwards.`
            : floor
              ? `Watching for splits added since ${formatDay(floor.slice(0, 10))}.`
              : ""}{" "}
          {/* Say the cadence outright. Once a day is slow enough that silence
              about it reads as "nothing is happening" — which is also why Sync
              now sits on the header and the Splitwise card, not only here. */}
          {mode === "live"
            ? `Checks once a day at ${clockLabel(at)}, and whenever you press Sync now.`
            : "Automatic checks are off — use Sync now."}
          {reviewAll &&
            " Everything imported waits for your ✓ under Transactions before it counts."}
        </span>
      </span>
      <button className="link-btn" onClick={onSync} disabled={syncing}>
        {syncing ? "syncing…" : "sync now"}
      </button>
    </div>
  );
}

/** Everything that has moved the Splitwise position since it was last anchored.
 *
 * Deliberately ignores the month selector — a debt from July is still owed in
 * September, so month-scoping this would answer the wrong question. The running
 * total lands exactly on the position card, which is what makes a disagreement
 * with the Splitwise app traceable to a row instead of something you re-anchor
 * away. */
export default function Splitwise({ ledger, onAnchor, onConfirm, confirming, onSync,
                                    syncing, onUpdate, onEdit, onDelete }) {
  if (!ledger) return <div className="panel">Loading…</div>;
  const { anchor, opening, position, rows = [], unconfirmed = [], sync } = ledger;
  const owed = position >= 0;

  return (
    <>
      <section className="cards">
        <div className="card balance-card">
          <div className="card-label">Splitwise</div>
          <div className={`card-value ${owed ? "credit" : "debit"}`}>
            {formatINRWhole(Math.abs(position))}
          </div>
          <div className="card-sub">{owed ? "owed to you" : "you owe"}</div>
          <button className="link-btn" onClick={onAnchor}>update</button>
        </div>
        <div className="card">
          <div className="card-label">Last matched to the app</div>
          <div className="card-value">
            {anchor ? formatDay(anchor.as_of_date) : <span className="muted">never</span>}
          </div>
          <div className="card-sub">
            {anchor ? `starting from ${formatINRWhole(opening)}` : "counting from zero"}
          </div>
          {/* The usual outcome of checking is that nothing was wrong. This
              records that without making you retype the figure. */}
          <button className="link-btn" onClick={onConfirm} disabled={confirming}>
            {confirming ? "marking…" : "still matches"}
          </button>
        </div>
        <div className="card">
          <div className="card-label">Splits since</div>
          <div className="card-value">{rows.length}</div>
          <div className="card-sub">
            {rows.length === 0 ? "nothing has moved it" : "since you last matched it"}
          </div>
        </div>
      </section>

      {sync?.configured && (
        <SyncLine sync={sync} onSync={onSync} syncing={syncing} />
      )}

      <p className="strip-hint">
        Every transaction that has moved your position since you last copied the figure
        across from the Splitwise app, newest first. <strong>Effect</strong> is what each
        one did to the figure above — so if the app disagrees, the row where they diverge
        is on this page. Notes are editable here, same as in the transaction list.
        Splitwise stays the source of truth for who owes what; this is your own net
        position.
      </p>

      {unconfirmed.length > 0 && (
        <div className="review-banner">
          <strong>
            {unconfirmed.length} split{unconfirmed.length === 1 ? "" : "s"} not counted yet.
          </strong>{" "}
          Imported from a bank SMS or the Splitwise app and still awaiting confirmation, so
          they aren't in the figure above. Confirm them under Transactions and they'll join
          the ledger — this is the usual reason a position won't reconcile.
        </div>
      )}

      {rows.length === 0 && unconfirmed.length === 0 ? (
        <div className="panel">
          <div className="empty-state">
            <p>Nothing has moved your Splitwise position since you last set it.</p>
            <p className="hint">
              Tick <strong>Split with others</strong> on a transaction and enter your share,
              or tag one <strong>Splitwise</strong> to settle up — either shows up here.
            </p>
          </div>
        </div>
      ) : (
        <div className="panel">
          <table className="txn-table ledger-table">
            <thead>
              <tr>
                <th>Date</th>
                <th>Merchant</th>
                <th className="right">Paid</th>
                <th className="right">Your share</th>
                <th className="right">Effect</th>
                <th>Note</th>
                <th aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {rows.map((t) => (
                <Row key={t.id} t={t} onUpdate={onUpdate} onEdit={onEdit} onDelete={onDelete} />
              ))}
            </tbody>
          </table>

          {unconfirmed.length > 0 && (
            <>
              <h4 className="ledger-subhead">Not counted yet</h4>
              <table className="txn-table ledger-table">
                <tbody>
                  {unconfirmed.map((t) => (
                    <Row key={t.id} t={t} onUpdate={onUpdate} onEdit={onEdit} onDelete={onDelete} />
                  ))}
                </tbody>
              </table>
            </>
          )}
        </div>
      )}
    </>
  );
}
