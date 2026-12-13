import { useEffect } from "react";
import { formatDay, formatINR } from "../format.js";

/** What the To get back card adds up: each loan or paid-on-behalf payment, and
 *  each repayment, newest first. Comes with /api/stats, so it works offline. */
export default function ReceivablesModal({ ledger, total, onClose }) {
  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const rows = ledger?.rows ?? [];
  const categories = (ledger?.categories ?? []).join(" or ");

  return (
    <>
      <div className="sheet-backdrop" onClick={onClose} />
      <div className="split-dialog" role="dialog" aria-modal="true" aria-label="Money to get back">
        <div className="add-header">
          <h3>To get back</h3>
          <button type="button" className="split-close" onClick={onClose} aria-label="Close">✕</button>
        </div>

        {rows.length === 0 ? (
          <p className="muted">
            Nothing owed to you. Tag a payment {categories || "Lending"} and it shows up here;
            tag the money coming back the same way and it comes off.
          </p>
        ) : (
          <ul className="receivable-rows">
            {rows.map((r) => (
              <li key={r.id}>
                <span className="receivable-main">
                  <span className="receivable-who">{r.counterparty ?? "unknown"}</span>
                  <span className="receivable-meta">
                    {formatDay(r.txn_date)} · {r.direction === "credit" ? "paid back" : r.category}
                    {r.note ? ` · ${r.note}` : ""}
                  </span>
                </span>
                <span className={`receivable-amount ${r.direction === "credit" ? "debit" : "credit"}`}>
                  {r.direction === "credit" ? "−" : "+"}
                  {formatINR(r.amount)}
                </span>
              </li>
            ))}
            <li className="receivable-total">
              <span>Total to get back</span>
              <span className="receivable-amount credit">{formatINR(total)}</span>
            </li>
          </ul>
        )}

        {ledger?.since && (
          <p className="chart-note">Counting from {formatDay(ledger.since)}. Earlier ones stay as spending.</p>
        )}
      </div>
    </>
  );
}
