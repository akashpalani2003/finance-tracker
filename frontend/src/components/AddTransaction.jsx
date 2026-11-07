import { useEffect, useMemo, useRef, useState } from "react";
import { formatINRWhole, today } from "../format.js";
import CategoryField from "./CategoryField.jsx";

// Even splits, from two people up to six. Anything beyond that is rare enough
// to be worth typing.
const SPLIT_FRACTIONS = [
  ["\u00bd", 2],
  ["\u2153", 3],
  ["\u00bc", 4],
  ["\u2155", 5],
  ["\u2159", 6],
];

/** Rupees to the paisa: 14.1 * 3 must not land in the field as 42.300000000000004. */
const toPaisa = (n) => String(Math.round(n * 100) / 100);

/** An even share of `amount`, to the paisa — 1000/3 must not land in the field
 *  as 333.3333333333333. */
const evenShare = (amount, parts) => String(Math.round((amount / parts) * 100) / 100);

function blankForm(overrides = {}) {
  return {
    amount: "",
    direction: "debit",
    txn_date: today(),
    counterparty: "",
    category: "",
    note: "",
    split: false,
    own_share: "",
    instrument: "",
    quantity: "",
    price: "",
    // Set once the amount is typed by hand, so changing quantity or price later
    // stops recomputing it. The amount is the cash that moved, which brokerage and
    // duties make differ from quantity x price, and that difference is theirs.
    amountManual: false,
    ...overrides,
  };
}

/** The form's shape for a transaction already on record. */
function formFor(txn) {
  return blankForm({
    amount: String(txn.amount ?? ""),
    direction: txn.direction ?? "debit",
    txn_date: txn.txn_date ?? today(),
    counterparty: txn.counterparty ?? "",
    category: txn.category ?? "",
    note: txn.note ?? "",
    // A stored share means this row was split; show the control already open.
    split: txn.own_share != null,
    own_share: txn.own_share != null ? String(txn.own_share) : "",
    instrument: txn.instrument ?? "",
    quantity: txn.quantity != null ? String(txn.quantity) : "",
    price: txn.price != null ? String(txn.price) : "",
    // An existing row's amount is whatever was recorded; never rewrite it on open.
    amountManual: true,
  });
}

/** Entry form for hand-typed transactions.
 *
 * Two shapes from one component: an always-visible panel on desktop (tab between
 * fields, Enter to save) and a bottom sheet on phones opened by the floating +.
 * Speed comes from three shortcuts — merchant autocomplete that carries the
 * category forward, one-tap chips for frequent merchants, and saved templates
 * for fixed monthly items.
 */
export default function AddTransaction({
  categories,
  merchants,
  instruments,
  recurring,
  investmentCategories = [],
  unitCategories = [],
  atSourceCategories = [],
  settlementCategories = [],
  open,
  onClose,
  onCreate,
  // A transaction to correct rather than a new one to add. Same form either way:
  // splits, fund names and the category field all matter as much when fixing a
  // row as when writing it, and rebuilding them inline would mean two copies.
  editing = null,
  onUpdate,
}) {
  const [form, setForm] = useState(blankForm);
  const [saving, setSaving] = useState(false);
  const [justSaved, setJustSaved] = useState(null);
  const amountRef = useRef(null);

  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.value }));

  // Typing the amount by hand takes it out of the quantity x price calculation.
  const setAmount = (e) =>
    setForm((f) => ({ ...f, amount: e.target.value, amountManual: true }));

  // Quantity and price work out the amount until the amount is edited itself.
  const setUnitField = (key) => (e) =>
    setForm((f) => {
      const next = { ...f, [key]: e.target.value };
      const q = Number(next.quantity);
      const p = Number(next.price);
      const both = next.quantity !== "" && next.price !== "" && q > 0 && p >= 0;
      return both && !next.amountManual ? { ...next, amount: toPaisa(q * p) } : next;
    });

  useEffect(() => {
    if (open) amountRef.current?.focus();
  }, [open]);

  // Re-seed whenever a different row is picked for editing, and reset to a
  // blank form on the way back out.
  useEffect(() => {
    setForm(editing ? formFor(editing) : blankForm());
  }, [editing]);

  // Top merchants for the one-tap chips; the rest still autocomplete.
  const chips = useMemo(() => merchants.slice(0, 6), [merchants]);

  const isInvestment = investmentCategories.includes(form.category);
  // Shares or fund units can be counted, so the entry can say how many and at what.
  const hasUnits = isInvestment && unitCategories.includes(form.category);
  // Deducted at source: the entry deliberately behaves unlike every other one,
  // so it has to say so rather than silently skipping the balance.
  const isAtSource =
    form.direction === "debit" && atSourceCategories.includes(form.category);
  // Settling up: the money moves, but none of it was yours to spend or earn.
  const isSettlement = settlementCategories.includes(form.category);

  const applyMerchant = (merchant) => {
    setForm((f) => ({
      ...f,
      counterparty: merchant.counterparty,
      category: merchant.category ?? f.category,
      direction: merchant.direction ?? f.direction,
    }));
    amountRef.current?.focus();
  };

  const applyTemplate = (template) => {
    setForm(blankForm({
      amount: String(template.amount ?? ""),
      direction: template.direction ?? "debit",
      counterparty: template.counterparty ?? "",
      category: template.category ?? "",
      note: template.note ?? "",
    }));
    amountRef.current?.focus();
  };

  // Typing a known merchant pulls its usual category across automatically.
  const onMerchantBlur = () => {
    if (form.category) return;
    const match = merchants.find(
      (m) => m.counterparty?.toLowerCase() === form.counterparty.trim().toLowerCase()
    );
    if (match?.category) setForm((f) => ({ ...f, category: match.category }));
  };

  // Naming a fund you've bought before implies its type, the same way a known
  // merchant implies its category.
  const onInstrumentBlur = () => {
    if (form.category) return;
    const match = instruments.find(
      (i) => i.instrument?.toLowerCase() === form.instrument.trim().toLowerCase()
    );
    if (match?.category) setForm((f) => ({ ...f, category: match.category }));
  };

  const amountValue = Number(form.amount);
  const shareValue = Number(form.own_share);
  const hasAmount = form.amount !== "" && Number.isFinite(amountValue) && amountValue >= 0;
  const hasShare =
    form.split && form.own_share !== "" && Number.isFinite(shareValue) && shareValue >= 0;
  // A ₹0 row is allowed only alongside a share — that's a friend covering the
  // whole bill. Without one it records nothing at all.
  const quantityValue = Number(form.quantity);
  const priceValue = Number(form.price);
  const hasQuantity = hasUnits && form.quantity !== "" && quantityValue > 0;
  const hasPrice = hasUnits && form.price !== "" && Number.isFinite(priceValue) && priceValue >= 0;
  // A quantity of zero or less describes nothing; a blank one is simply not recorded.
  const unitsValid = !hasUnits || form.quantity === "" || quantityValue > 0;
  const canSave =
    hasAmount && unitsValid && (amountValue > 0 || (hasShare && shareValue > 0));
  // Brokerage, STT and stamp duty: what was paid beyond quantity x price.
  const charges = hasQuantity && hasPrice ? amountValue - quantityValue * priceValue : 0;

  // What the entry actually means, spelled out so the arithmetic is never a
  // guess. `share` is what counts as yours; the rest moves on Splitwise.
  const share = hasShare ? shareValue : amountValue;
  const splitDelta = form.direction === "credit" ? share - amountValue : amountValue - share;

  const save = async (e) => {
    e?.preventDefault();
    if (!canSave || saving) return;
    setSaving(true);
    // Every field goes in each time, nulls included: the server treats a field
    // present as null as "clear this", which is how a share or fund name is
    // removed rather than left behind.
    const body = {
      amount: amountValue,
      direction: form.direction,
      txn_date: form.txn_date,
      counterparty: form.counterparty.trim() || null,
      category: form.category || null,
      note: form.note.trim() || null,
      own_share: hasShare ? shareValue : null,
      instrument: isInvestment ? form.instrument.trim() || null : null,
      quantity: hasQuantity ? quantityValue : null,
      price: hasQuantity && hasPrice ? priceValue : null,
    };
    try {
      if (editing) {
        // Matches what inline category editing already does, so re-tagging a
        // merchant here teaches the rule the same way.
        await onUpdate(editing.id, {
          ...body,
          remember: Boolean(body.category),
          // Correcting a row the SMS parser wasn't sure about is confirming it;
          // making the user then also tap ✓ would be asking twice.
          ...(editing.needs_review ? { needs_review: false } : {}),
        });
        onClose();
      } else {
        await onCreate(body);
        setJustSaved(`${form.direction === "credit" ? "+" : "−"}${formatINRWhole(share)}`);
        setTimeout(() => setJustSaved(null), 2500);
        // Keep the date so a run of same-day entries doesn't need resetting.
        setForm(blankForm({ txn_date: form.txn_date }));
        amountRef.current?.focus();
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className={`add-panel ${open ? "open" : ""} ${editing ? "editing" : ""}`}>
      <div className="add-header">
        <h3>{editing ? "Edit transaction" : "Add transaction"}</h3>
        <button type="button" className="sheet-close" onClick={onClose} aria-label="Close">
          ✕
        </button>
      </div>

      {!editing && chips.length > 0 && (
        <div className="chip-row" role="group" aria-label="Frequent merchants">
          {chips.map((m) => (
            <button
              type="button"
              key={m.counterparty}
              className="chip"
              onClick={() => applyMerchant(m)}
            >
              {m.counterparty}
            </button>
          ))}
        </div>
      )}

      {!editing && recurring.length > 0 && (
        <div className="chip-row" role="group" aria-label="Recurring templates">
          {recurring.map((t) => (
            <button
              type="button"
              key={t.id}
              className="chip recurring"
              onClick={() => applyTemplate(t)}
              title={`${t.direction === "credit" ? "+" : "−"}${formatINRWhole(t.amount)}`}
            >
              ↻ {t.label}
            </button>
          ))}
        </div>
      )}

      <form className="add-form" onSubmit={save}>
        <div className="field amount-field">
          <label htmlFor="add-amount">
            {/* When splitting, this is the money that left your account, which
                may legitimately be nothing at all. */}
            {form.split ? (form.direction === "credit" ? "You received" : "You paid") : "Amount"}
          </label>
          <input
            id="add-amount"
            ref={amountRef}
            className="amount-input"
            type="number"
            inputMode="decimal"
            step="0.01"
            min="0"
            placeholder="0.00"
            value={form.amount}
            onChange={setAmount}
            required
          />
        </div>

        <div className="field type-field">
          <span className="label-text">Type</span>
          <div className="toggle" role="group" aria-label="Debit or credit">
            <button
              type="button"
              className={form.direction === "debit" ? "active debit" : ""}
              onClick={() => setForm((f) => ({ ...f, direction: "debit" }))}
            >
              Spent
            </button>
            <button
              type="button"
              className={form.direction === "credit" ? "active credit" : ""}
              onClick={() => setForm((f) => ({ ...f, direction: "credit" }))}
            >
              Received
            </button>
          </div>
        </div>

        <div className="field">
          <label htmlFor="add-date">Date</label>
          <input id="add-date" type="date" value={form.txn_date} onChange={set("txn_date")} />
        </div>

        <div className="field">
          <label htmlFor="add-merchant">Merchant</label>
          <input
            id="add-merchant"
            list="merchant-options"
            placeholder="who was it?"
            value={form.counterparty}
            onChange={set("counterparty")}
            onBlur={onMerchantBlur}
          />
          <datalist id="merchant-options">
            {merchants.map((m) => (
              <option key={m.counterparty} value={m.counterparty} />
            ))}
          </datalist>
        </div>

        <div className="field">
          <label htmlFor="add-category">Category</label>
          <CategoryField
            id="add-category"
            className=""
            placeholder="— none —"
            value={form.category}
            categories={categories}
            onChange={(category) => setForm((f) => ({ ...f, category: category ?? "" }))}
          />
          {isAtSource && (
            <p className="field-note">Deducted at source — won't leave your bank.</p>
          )}
          {isSettlement && (
            <p className="field-note">
              {form.direction === "credit"
                ? "Settling up — into your bank, and you're owed that much less."
                : "Settling up — out of your bank, and you owe that much less."}{" "}
              Counts as neither income nor spending.
            </p>
          )}
        </div>

        {/* Only for investments: which fund or stock this money went into. */}
        {isInvestment && (
          <div className="field">
            <label htmlFor="add-instrument">Fund / stock</label>
            <input
              id="add-instrument"
              list="instrument-options"
              placeholder="which one?"
              value={form.instrument}
              onChange={set("instrument")}
              onBlur={onInstrumentBlur}
            />
            <datalist id="instrument-options">
              {instruments.map((i) => (
                <option key={i.instrument} value={i.instrument} />
              ))}
            </datalist>
          </div>
        )}

        {/* Only for categories that hold countable units. Optional: blank means
            the entry is just money, as before. */}
        {hasUnits && (
          <div className="field units-field">
            <div className="units-inputs">
              <div>
                <label htmlFor="add-quantity">Quantity</label>
                <input
                  id="add-quantity"
                  type="number"
                  inputMode="decimal"
                  step="any"
                  min="0"
                  placeholder="shares / units"
                  value={form.quantity}
                  onChange={setUnitField("quantity")}
                />
              </div>
              <div>
                <label htmlFor="add-price">Price per unit</label>
                <input
                  id="add-price"
                  type="number"
                  inputMode="decimal"
                  step="any"
                  min="0"
                  placeholder="0.00"
                  value={form.price}
                  onChange={setUnitField("price")}
                />
              </div>
            </div>
            {hasQuantity && hasPrice && (
              <p className="field-note">
                {formatINRWhole(quantityValue * priceValue)} for the units
                {Math.abs(charges) >= 0.5 && (
                  <>
                    {" · "}
                    {charges > 0 ? "charges " : "less "}
                    {formatINRWhole(Math.abs(charges))}
                  </>
                )}
              </p>
            )}
          </div>
        )}

        <div className="field note-field">
          <label htmlFor="add-note">Note</label>
          <input
            id="add-note"
            placeholder="what was this for?"
            value={form.note}
            onChange={set("note")}
          />
        </div>

        {/* Available for YuLife entries too: spending credit on a shared meal
            still leaves someone owing real money. */}
        <div className="field split-field">
          <label className="split-check">
            <input
              type="checkbox"
              checked={form.split}
              onChange={(e) =>
                setForm((f) => ({ ...f, split: e.target.checked, own_share: "" }))
              }
            />
            <span>Split with others</span>
          </label>

          {form.split && (
            <div className="split-body">
              <div className="split-input">
                <label htmlFor="add-share">Your share</label>
                <input
                  id="add-share"
                  type="number"
                  inputMode="decimal"
                  step="0.01"
                  min="0"
                  placeholder="0.00"
                  value={form.own_share}
                  onChange={set("own_share")}
                />
              </div>
              {/* An even split is the common case, so it shouldn't need mental
                  arithmetic. Wraps to its own line when space is tight. */}
              <div className="split-fractions" role="group" aria-label="Split evenly">
                {SPLIT_FRACTIONS.map(([symbol, parts]) => (
                  <button
                    key={parts}
                    type="button"
                    className="split-fraction"
                    title={`Your share is one ${parts === 2 ? "half" : `of ${parts}`}`}
                    disabled={!hasAmount || amountValue === 0}
                    onClick={() =>
                      setForm((f) => ({ ...f, own_share: evenShare(Number(f.amount), parts) }))
                    }
                  >
                    {symbol}
                  </button>
                ))}
              </div>
              {/* Says exactly what the two numbers will do, so the direction of
                  the split is never something to work out in your head. */}
              <p className="split-readout">
                Counts as {formatINRWhole(share)}{" "}
                {form.direction === "credit" ? "received" : "spent"}
                {splitDelta !== 0 && (
                  <>
                    {" · owed to you "}
                    <strong className={splitDelta > 0 ? "credit" : "debit"}>
                      {splitDelta > 0 ? "+" : "−"}
                      {formatINRWhole(Math.abs(splitDelta))}
                    </strong>
                  </>
                )}
              </p>
            </div>
          )}
        </div>

        <div className="add-actions">
          <button type="submit" className="save-btn" disabled={!canSave || saving}>
            {saving ? "Saving…" : editing ? "Save changes" : "Add"}
          </button>
          {editing && (
            <button type="button" className="link-btn" onClick={onClose}>
              Cancel
            </button>
          )}
          {justSaved && <span className="saved-flash">Added {justSaved}</span>}
        </div>
      </form>
    </div>
  );
}
