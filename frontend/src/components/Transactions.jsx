import { useEffect, useState } from "react";
import { formatDay, formatINR } from "../format.js";
import CategoryField from "./CategoryField.jsx";
import { canSplit } from "./SplitModal.jsx";

// Sources that aren't the user's own typing. Rendered as a quiet provenance
// pill so a row's origin is visible without implying anything is wrong with it.
const IMPORTED = new Set(["sms", "splitwise"]);

/** One editable cell: shows `value`, saves on Enter or when you tab away.
 *
 *  Shared rather than copied, because of the effect below — useState only seeds
 *  on mount, and a row keeps its instance across refreshes, so without it a
 *  value changed elsewhere (the edit form, an import) keeps showing the old text
 *  until the page is reloaded.
 */
function InlineText({ value, className, placeholder, ariaLabel, onSave }) {
  const [draft, setDraft] = useState(value ?? "");

  useEffect(() => {
    setDraft(value ?? "");
  }, [value]);

  return (
    <input
      className={className}
      placeholder={placeholder}
      aria-label={ariaLabel}
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={() => {
        if (draft !== (value ?? "")) onSave(draft);
      }}
      onKeyDown={(e) => e.key === "Enter" && e.target.blur()}
    />
  );
}

/** Inline note field. Exported because the Splitwise ledger shows notes too, and
 *  a second copy would be a second place to forget the effect above. */
export function NoteInput({ txn, onUpdate }) {
  return (
    <InlineText
      value={txn.note}
      className="note-input"
      placeholder="what was this?"
      ariaLabel="Note"
      onSave={(note) => onUpdate(txn.id, { note })}
    />
  );
}

/** The merchant, editable while a row is still being reviewed.
 *
 *  The bank writes payee names for its own purposes — cut to 12 characters, or
 *  naming the shop's payment provider or its owner rather than the shop. Being
 *  able to correct that here, before ✓, is what makes the row match everything
 *  else and lets its category stick to a name you recognise.
 */
export function MerchantInput({ txn, onUpdate }) {
  return (
    <InlineText
      value={txn.counterparty}
      className="merchant-input"
      placeholder="who was it?"
      ariaLabel="Merchant"
      onSave={(counterparty) => onUpdate(txn.id, { counterparty: counterparty.trim() || null })}
    />
  );
}

export default function Transactions({
  transactions,
  pending = [],
  categories,
  onUpdate,
  onAcceptAll,
  onEdit,
  onSplit,
  onDelete,
  onDiscardPending,
}) {
  if (transactions.length === 0 && pending.length === 0) {
    return (
      <div className="panel">
        <div className="empty-state">
          <p>Nothing recorded for this month yet.</p>
          <p className="hint">
            Add your first transaction above — or run{" "}
            <code>python -m backend.seed_demo</code> to load demo data and explore.
          </p>
        </div>
      </div>
    );
  }

  // Imported rows waiting to be accepted — a bank SMS the parser wasn't sure of,
  // or a Splitwise row (which may be every one of them, while the import is
  // being held for review). They're excluded from every card and chart until
  // confirmed, so they'd otherwise sit in the list looking exactly like rows
  // that count. Sorting is stable, so each group keeps its date order.
  const inReviewRows = transactions.filter((t) => t.needs_review);
  const reviewCount = inReviewRows.length;
  // The banner has to name the source, because "couldn't be read with
  // confidence" is simply untrue of a Splitwise row — those figures are exact,
  // and the row is waiting for a different reason entirely.
  const reviewSources = new Set(inReviewRows.map((t) => t.source));
  const ordered =
    reviewCount === 0
      ? transactions
      : [...transactions].sort(
          (a, b) => Boolean(b.needs_review) - Boolean(a.needs_review),
        );

  return (
    <div className="panel">
      {reviewCount > 0 && (
        <div className="review-banner">
          <span>
            <strong>
              {reviewCount} {reviewCount === 1 ? "entry needs" : "entries need"} checking.
            </strong>{" "}
            {/* Deliberately true whether rows are held because the parser wasn't
                sure, because they may duplicate something, or because every
                import is being held — which of those applies to a given row is
                what its own note is for. */}
            {reviewSources.has("splitwise") && reviewSources.has("sms")
              ? "Imported from a bank SMS or from the Splitwise app."
              : reviewSources.has("splitwise")
                ? "Imported from the Splitwise app."
                : "Imported from a bank SMS."}{" "}
            They're left out of your balance and charts until you confirm them with ✓,
            and anything that might duplicate a row you already have says so in its note.
          </span>
          {onAcceptAll && (
            <button
              className="retry-btn"
              onClick={() => onAcceptAll(inReviewRows.map((t) => t.id))}
            >
              Accept all
            </button>
          )}
        </div>
      )}
      {/* Cells carry data-label so the same markup can render as a table on
          desktop and as stacked cards on phones — see the media query. */}
      <table className="txn-table">
        <thead>
          <tr>
            <th>Date</th>
            <th>Merchant</th>
            <th>Category</th>
            <th>Note</th>
            <th className="right">Amount</th>
            <th aria-label="Actions" />
          </tr>
        </thead>
        <tbody>
          {/* Queued entries sit at the top until the Mac accepts them. They have
              no server id yet, so category and note aren't editable here. */}
          {pending.map((p) => (
            <tr key={p.client_id} className="pending-row">
              <td className="date-cell" data-label="Date">
                {formatDay(p.txn_date)}
              </td>
              <td className="cp-cell" data-label="Merchant">
                {p.counterparty ?? <span className="muted">unknown</span>}
                <span className="pending-pill">pending</span>
                {p.instrument && <span className="instrument-line">{p.instrument}</span>}
              </td>
              <td data-label="Category">
                <span className="muted">{p.category ?? "—"}</span>
              </td>
              <td data-label="Note">
                <span className="muted">{p.note ?? "—"}</span>
              </td>
              <td className={`right amount ${p.direction}`} data-label="Amount">
                {p.amount !== 0 && (p.direction === "credit" ? "+" : "−")}
                {formatINR(p.amount)}
                {p.own_share != null && (
                  <span className="share-line">
                    {p.own_share === 0 ? "settled up" : `your share ${formatINR(p.own_share)}`}
                  </span>
                )}
              </td>
              <td className="actions-cell">
                <button
                  className="icon-btn danger"
                  onClick={() => onDiscardPending(p)}
                  aria-label="Discard queued entry"
                  title="Discard this queued entry"
                >
                  ✕
                </button>
              </td>
            </tr>
          ))}
          {ordered.map((t) => {
            // SQLite hands back 0/1, and `0 && <span/>` renders a literal 0 in
            // React — which is how a stray zero appeared on every row.
            const inReview = Boolean(t.needs_review);
            return (
            <tr key={t.id} className={inReview ? "review-row" : undefined}>
              <td className="date-cell" data-label="Date">
                {formatDay(t.txn_date)}
              </td>
              <td className="cp-cell" data-label="Merchant">
                {/* Editable while it's being reviewed, plain text once accepted —
                    then ✎ is the way in, as it is for the amount and the date. */}
                {inReview ? (
                  <MerchantInput txn={t} onUpdate={onUpdate} />
                ) : (
                  t.counterparty ?? <span className="muted">unknown</span>
                )}
                {inReview && <span className="review-pill">check</span>}
                {/* Provenance: this row came from somewhere other than your
                    own typing — the bank's SMS, or the group Splitwise app. */}
                {!inReview && IMPORTED.has(t.source) && (
                  <span className="source-pill">{t.source}</span>
                )}
                {/* The specific fund or stock, for investment rows. */}
                {t.instrument && <span className="instrument-line">{t.instrument}</span>}
                {t.quantity != null && (
                  <span className="instrument-line">
                    {t.quantity} × {t.price != null ? formatINR(t.price) : "—"}
                  </span>
                )}
                {/* The message itself — the only way to tell what an unread row
                    was actually about. */}
                {inReview && t.source === "sms" && (
                  <span className="raw-sms">{t.raw_text}</span>
                )}
              </td>
              <td data-label="Category">
                <CategoryField
                  value={t.category}
                  categories={categories}
                  onChange={(category) =>
                    onUpdate(t.id, { category, remember: Boolean(category) })
                  }
                />
              </td>
              <td data-label="Note">
                <NoteInput txn={t} onUpdate={onUpdate} />
              </td>
              <td className={`right amount ${t.direction}`} data-label="Amount">
                {/* The full amount that moved through the account. When the row
                    is split, only `own_share` of it counts as yours — and that's
                    the figure the cards above are built from, so it's shown too
                    rather than left to be worked out. */}
                {/* An unread row can have no amount at all — showing −₹0.00
                    would claim the parser found one. */}
                {t.amount == null ? (
                  <span className="muted">—</span>
                ) : (
                  <>
                    {t.amount !== 0 && (t.direction === "credit" ? "+" : "−")}
                    {formatINR(t.amount)}
                  </>
                )}
                {t.own_share != null && (
                  <span className="share-line">
                    {t.own_share === 0 ? "settled up" : `your share ${formatINR(t.own_share)}`}
                  </span>
                )}
                {/* Straight into the group app as a split you paid. It sits where
                    "your share" will appear once it's split; settlements and rows
                    already split or imported from the app don't get one. */}
                {onSplit && canSplit(t) && (
                  <button
                    type="button"
                    className="link-btn split-link"
                    onClick={() => onSplit(t)}
                    aria-label={`Split ${t.counterparty ?? "transaction"} in Splitwise`}
                    title="Split this payment in Splitwise"
                  >
                    split
                  </button>
                )}
                {/* −₹21,600 otherwise looks like money that left the account. */}
                {t.account === "external" && (
                  <span className="share-line">at source</span>
                )}
              </td>
              <td className="actions-cell">
                {/* Accepting the row as read. Anything actually wrong about it
                    goes through ✎ first, which saves and leaves it confirmed. */}
                {inReview && (
                  <button
                    className="icon-btn confirm"
                    onClick={() => onUpdate(t.id, { needs_review: false })}
                    aria-label={`Confirm ${t.counterparty ?? "transaction"}`}
                    title="Confirm — start counting this"
                  >
                    ✓
                  </button>
                )}
                {/* Category and note stay editable in place above — this is for
                    the rest: amount, date, merchant, the split, the fund. */}
                {onEdit && (
                  <button
                    className="icon-btn edit"
                    onClick={() => onEdit(t)}
                    aria-label={`Edit ${t.counterparty ?? "transaction"}`}
                    title="Edit"
                  >
                    ✎
                  </button>
                )}
                <button
                  className="icon-btn danger"
                  onClick={() => onDelete(t)}
                  aria-label={`Delete ${t.counterparty ?? "transaction"}`}
                  title="Delete"
                >
                  ✕
                </button>
              </td>
            </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
