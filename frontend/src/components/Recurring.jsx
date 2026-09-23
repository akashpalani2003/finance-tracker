import { useState } from "react";
import { formatINRWhole } from "../format.js";
import CategoryField from "./CategoryField.jsx";

const blank = { id: null, label: "", amount: "", direction: "debit", counterparty: "", category: "", day_of_month: "" };

/** Load a saved template back into the form for editing. The server upserts on
 *  `id`, so editing and creating are the same call. */
const formFor = (t) => ({
  id: t.id,
  label: t.label ?? "",
  amount: t.amount == null ? "" : String(t.amount),
  direction: t.direction ?? "debit",
  counterparty: t.counterparty ?? "",
  category: t.category ?? "",
  day_of_month: t.day_of_month == null ? "" : String(t.day_of_month),
});

/** Saved templates for fixed monthly items — rent, salary, subscriptions.
 * They appear as one-tap chips on the add form so they're never retyped. */
export default function Recurring({
  recurring,
  categories,
  atSourceCategories = [],
  onSave,
  onDelete,
}) {
  const [form, setForm] = useState(blank);
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.value });
  const editing = form.id != null;

  // A PF template behaves unlike the others, and that's easiest to understand
  // here rather than a month later when the chip fires.
  const isAtSource =
    form.direction === "debit" && atSourceCategories.includes(form.category);

  const amount = Number(form.amount);
  const canSave = form.label.trim() && Number.isFinite(amount) && amount > 0;

  const submit = async (e) => {
    e.preventDefault();
    if (!canSave) return;
    await onSave({
      // Present only when editing — the server upserts on it.
      id: form.id ?? undefined,
      label: form.label.trim(),
      amount,
      direction: form.direction,
      counterparty: form.counterparty.trim() || null,
      category: form.category || null,
      day_of_month: form.day_of_month ? Number(form.day_of_month) : null,
    });
    setForm(blank);
  };

  return (
    <div className="panel">
      <p className="strip-hint">
        Templates for things that repeat every month. They show up as ↻ chips on the add
        form — tap one to fill everything in, then just confirm the amount. ✎ opens one
        for changes; editing a template doesn't touch transactions already added from it.
      </p>

      {recurring.length > 0 && (
        <ul className="recurring-list">
          {recurring.map((t) => (
            <li key={t.id} className={form.id === t.id ? "editing-row" : undefined}>
              <span className="rec-label">{t.label}</span>
              <span className="rec-meta">
                {t.day_of_month ? `day ${t.day_of_month}` : "any day"}
                {t.category ? ` · ${t.category}` : ""}
              </span>
              <span className={`amount ${t.direction}`}>
                {t.direction === "credit" ? "+" : "−"}
                {formatINRWhole(t.amount)}
              </span>
              <button
                className="icon-btn edit"
                onClick={() => setForm(formFor(t))}
                aria-label={`Edit ${t.label}`}
                title="Edit"
              >
                ✎
              </button>
              <button
                className="icon-btn danger"
                onClick={() => {
                  // Editing the row being deleted would leave the form pointing
                  // at an id the server no longer has.
                  if (form.id === t.id) setForm(blank);
                  onDelete(t.id);
                }}
                aria-label={`Delete ${t.label}`}
              >
                ✕
              </button>
            </li>
          ))}
        </ul>
      )}

      <form className="add-form recurring-form" onSubmit={submit}>
        <div className="field">
          <label htmlFor="rec-label">Name</label>
          <input id="rec-label" placeholder="Rent" value={form.label} onChange={set("label")} />
        </div>
        <div className="field amount-field">
          <label htmlFor="rec-amount">Amount</label>
          <input
            id="rec-amount"
            type="number"
            inputMode="decimal"
            step="0.01"
            min="0"
            placeholder="0.00"
            value={form.amount}
            onChange={set("amount")}
          />
        </div>
        <div className="field">
          <label htmlFor="rec-direction">Type</label>
          <select id="rec-direction" value={form.direction} onChange={set("direction")}>
            <option value="debit">Spent</option>
            <option value="credit">Received</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="rec-merchant">Merchant</label>
          <input
            id="rec-merchant"
            placeholder="optional"
            value={form.counterparty}
            onChange={set("counterparty")}
          />
        </div>
        <div className="field">
          <label htmlFor="rec-category">Category</label>
          <CategoryField
            id="rec-category"
            className=""
            placeholder="— none —"
            value={form.category}
            categories={categories}
            onChange={(category) => setForm({ ...form, category: category ?? "" })}
          />
          {isAtSource && (
            <p className="field-note">Deducted at source — won't leave your bank.</p>
          )}
        </div>
        <div className="field">
          <label htmlFor="rec-day">Day of month</label>
          <input
            id="rec-day"
            type="number"
            min="1"
            max="31"
            placeholder="e.g. 2"
            value={form.day_of_month}
            onChange={set("day_of_month")}
          />
        </div>
        <div className="add-actions">
          <button type="submit" className="save-btn" disabled={!canSave}>
            {editing ? "Save changes" : "Save template"}
          </button>
          {editing && (
            <button type="button" className="link-btn" onClick={() => setForm(blank)}>
              Cancel
            </button>
          )}
        </div>
      </form>
    </div>
  );
}
