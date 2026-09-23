import { formatINRWhole } from "../format.js";
import Transactions from "./Transactions.jsx";

/** The YuLife pot: real rupees earned through work, held outside the bank.
 *
 * The one rule worth stating plainly on the page is that this money counts as
 * income and as spending like any other, but never moves the bank balance —
 * otherwise the Current balance card would look wrong to anyone comparing it
 * against the bank's own figure.
 *
 * Rows land here by category: tag an entry YuLife and it belongs to this pot.
 */
export default function YuLife({
  stats,
  transactions,
  categories,
  onUpdate,
  onEdit,
  onDelete,
  onAnchor,
}) {
  const balance = stats?.yulife_balance ?? null;
  const rows = transactions.filter((t) => t.account === "yulife");
  const total = (direction) =>
    rows.filter((t) => t.direction === direction).reduce((sum, t) => sum + t.amount, 0);
  const earned = total("credit");
  const spent = total("debit");

  return (
    <div className="yulife">
      <section className="cards">
        <div className="card balance-card">
          <div className="card-label">YuLife balance</div>
          {balance == null ? (
            <button className="set-balance-btn" onClick={onAnchor}>
              Set your balance
            </button>
          ) : (
            <>
              <div className={`card-value ${balance >= 0 ? "credit" : "debit"}`}>
                {formatINRWhole(balance)}
              </div>
              <button className="link-btn" onClick={onAnchor}>
                update
              </button>
            </>
          )}
        </div>
        <div className="card">
          <div className="card-label">Earned this month</div>
          <div className="card-value credit">{formatINRWhole(earned)}</div>
        </div>
        <div className="card">
          <div className="card-label">Spent this month</div>
          <div className="card-value debit">{formatINRWhole(spent)}</div>
        </div>
      </section>

      <p className="strip-hint">
        Money earned through YuLife at work. It counts toward your Income and Expenses
        like anything else, but it never moves your bank balance — it was never in the
        account. Tag an entry with a YuLife category and it lands here.
      </p>

      {rows.length === 0 ? (
        <div className="panel">
          <div className="empty-state">
            <p>Nothing recorded in YuLife this month.</p>
            <p className="hint">
              Add a transaction and pick <strong>YuLife</strong> as the category — it'll
              show up here instead of coming out of your bank balance.
            </p>
          </div>
        </div>
      ) : (
        <Transactions
          transactions={rows}
          categories={categories}
          onUpdate={onUpdate}
          onEdit={onEdit}
          onDelete={onDelete}
        />
      )}
    </div>
  );
}
