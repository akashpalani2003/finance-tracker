import { useEffect, useMemo, useState } from "react";
import * as api from "../api.js";
import { formatDay, formatINR } from "../format.js";

/** Whether a row can be sent to the group app as a split.
 *
 * Mirrors `splitwise_sync.splittable` on the server, which is the one that
 * decides — this only keeps the button off rows that would be refused.
 */
export function canSplit(t) {
  return (
    t.direction === "debit" &&
    t.source !== "splitwise" &&
    t.own_share == null &&
    t.amount != null &&
    t.amount > 0 &&
    Boolean(t.txn_date)
  );
}

const TYPES = [
  { key: "EQUAL", label: "Equally" },
  { key: "EXACT", label: "Exact amounts" },
  { key: "SHARES", label: "By shares" },
];

const toPaise = (v) => Math.round(Number(v) * 100);

/** The group app's SHARES rule, repeated so the preview matches what saves:
 *  floor everyone to the paisa, then give the leftover paise one at a time to
 *  whoever flooring shortchanged most. (The app's AddExpenseModal does the same.) */
function sharesSplit(amount, units) {
  const total = Object.values(units).reduce((a, b) => a + b, 0);
  if (!total) return {};
  const paise = toPaise(amount);
  const exact = Object.fromEntries(
    Object.entries(units).map(([id, u]) => [id, (paise * u) / total]));
  const owed = Object.fromEntries(Object.entries(exact).map(([id, v]) => [id, Math.floor(v)]));
  let left = paise - Object.values(owed).reduce((a, b) => a + b, 0);
  const byShortfall = Object.keys(exact).sort((a, b) => (exact[b] - owed[b]) - (exact[a] - owed[a]));
  for (let i = 0; left > 0; i = (i + 1) % byShortfall.length, left -= 1) owed[byShortfall[i]] += 1;
  return Object.fromEntries(Object.entries(owed).map(([id, p]) => [id, p / 100]));
}

/** A small version of the group app's "add expense" form, for a payment that's
 *  already in the tracker. Payer is always you: it's money that left your account. */
export default function SplitModal({ txn, onClose, onDone }) {
  const [options, setOptions] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [groupId, setGroupId] = useState(null);
  const [description, setDescription] = useState(txn.counterparty ?? "");
  const [picked, setPicked] = useState([]);
  const [type, setType] = useState("EQUAL");
  const [amounts, setAmounts] = useState({});
  const [units, setUnits] = useState({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    let live = true;
    api.getSplitwiseGroups()
      .then((o) => {
        if (!live) return;
        setOptions(o);
        if (o.groups.length) {
          setGroupId(o.groups[0].id);
          setPicked([o.me]);
        }
      })
      .catch((e) => live && setLoadError(e.message));
    return () => { live = false; };
  }, []);

  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && !saving && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, saving]);

  const group = options?.groups.find((g) => g.id === groupId);
  const me = options?.me;
  const amount = Number(txn.amount);
  const others = picked.filter((id) => id !== me);

  const toggle = (id) =>
    setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]));

  const chooseGroup = (id) => {
    setGroupId(id);
    setPicked([me]);
    setAmounts({});
    setUnits({});
  };

  // What each picked person owes, as far as this window can tell before saving.
  const owed = useMemo(() => {
    if (!picked.length) return {};
    if (type === "EXACT") {
      return Object.fromEntries(picked.map((id) => [id, Number(amounts[id]) || 0]));
    }
    if (type === "SHARES") {
      return sharesSplit(amount, Object.fromEntries(
        picked.map((id) => [id, Math.max(0, Number(units[id] ?? 1) || 0)])));
    }
    const each = Math.round((amount / picked.length) * 100) / 100;
    return Object.fromEntries(picked.map((id) => [id, each]));
  }, [picked, type, amounts, units, amount]);

  const exactLeft = type === "EXACT"
    ? (toPaise(amount) - picked.reduce((s, id) => s + toPaise(Number(amounts[id]) || 0), 0)) / 100
    : 0;
  const sharesBad = type === "SHARES" && picked.some((id) => !(Number(units[id] ?? 1) > 0));

  const problem =
    !group ? null
      : others.length === 0 ? "Pick at least one person to split with"
      : type === "EXACT" && Math.abs(exactLeft) >= 0.005
        ? `${formatINR(Math.abs(exactLeft))} ${exactLeft > 0 ? "still to assign" : "too much"}`
      : sharesBad ? "Every share must be above zero"
      : null;

  const mine = me != null && picked.includes(me) ? owed[me] ?? 0 : 0;

  const save = async (e) => {
    e.preventDefault();
    if (problem || saving || !group) return;
    setSaving(true);
    setError(null);
    try {
      const result = await api.splitTransaction(txn.id, {
        group_id: group.id,
        split_type: type,
        description: description.trim() || null,
        people: picked.map((id) => ({
          user_id: id,
          ...(type === "EXACT" && { amount: Number(amounts[id]) || 0 }),
          ...(type === "SHARES" && { units: Number(units[id] ?? 1) }),
        })),
      });
      onDone(result);
    } catch (err) {
      setError(err.message);
      setSaving(false);
    }
  };

  return (
    <>
      <div className="sheet-backdrop" onClick={() => !saving && onClose()} />
      <div className="split-dialog" role="dialog" aria-modal="true" aria-label="Split this payment">
        <div className="add-header">
          <h3>Split in Splitwise</h3>
          <button type="button" className="split-close" onClick={onClose}
                  disabled={saving} aria-label="Close">✕</button>
        </div>

        <p className="split-summary">
          <span className="amount debit">{formatINR(amount)}</span>
          {" · "}{txn.counterparty ?? "unknown"}{" · "}{formatDay(txn.txn_date)}
          <span className="split-paid">paid by you</span>
        </p>

        {loadError && <p className="split-error">Could not load your groups: {loadError}</p>}
        {!options && !loadError && <p className="muted">Loading your groups…</p>}
        {options && options.groups.length === 0 && (
          <p className="split-error">You're not in any group this tracker can split in.</p>
        )}

        {group && (
          <form className="split-form" onSubmit={save}>
            <label className="field">
              <span>Description</span>
              <input value={description} maxLength={200}
                     onChange={(e) => setDescription(e.target.value)}
                     placeholder={txn.counterparty ?? "What was it for?"} />
            </label>

            {options.groups.length > 1 && (
              <label className="field">
                <span>Group</span>
                <select value={groupId} onChange={(e) => chooseGroup(Number(e.target.value))}>
                  {options.groups.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
                </select>
              </label>
            )}

            <div className="field">
              <span>Split with{options.groups.length === 1 ? ` · ${group.name}` : ""}</span>
              <div className="chip-row split-people" role="group" aria-label="People">
                {group.members.map((m) => (
                  <button type="button" key={m.id}
                          className={`chip ${picked.includes(m.id) ? "picked" : ""}`}
                          aria-pressed={picked.includes(m.id)}
                          onClick={() => toggle(m.id)}>
                    {m.id === me ? "You" : m.name}
                  </button>
                ))}
              </div>
            </div>

            <div className="split-types" role="tablist" aria-label="How to split">
              {TYPES.map((t) => (
                <button type="button" key={t.key} role="tab" aria-selected={type === t.key}
                        className={`split-type ${type === t.key ? "active" : ""}`}
                        onClick={() => setType(t.key)}>
                  {t.label}
                </button>
              ))}
            </div>

            {picked.length > 0 && (
              <ul className="split-rows">
                {group.members.filter((m) => picked.includes(m.id)).map((m) => (
                  <li key={m.id}>
                    <span className="split-name">{m.id === me ? "You" : m.name}</span>
                    {type === "EXACT" && (
                      <input inputMode="decimal" className="split-input" aria-label={`${m.name} owes`}
                             value={amounts[m.id] ?? ""} placeholder="0.00"
                             onChange={(e) => setAmounts({ ...amounts, [m.id]: e.target.value })} />
                    )}
                    {type === "SHARES" && (
                      <input inputMode="decimal" className="split-input" aria-label={`${m.name}'s shares`}
                             value={units[m.id] ?? "1"}
                             onChange={(e) => setUnits({ ...units, [m.id]: e.target.value })} />
                    )}
                    {type !== "EXACT" && <span className="split-owes">{formatINR(owed[m.id] ?? 0)}</span>}
                  </li>
                ))}
              </ul>
            )}

            <p className="split-readout">
              {problem ? (
                <span className="debit">{problem}</span>
              ) : (
                <>
                  Counts as {formatINR(mine)} spent · owed to you{" "}
                  <span className="credit">+{formatINR(amount - mine)}</span>
                  {type === "EQUAL" && " (the app settles any odd paisa)"}
                </>
              )}
            </p>

            {error && <p className="split-error">{error}</p>}

            <div className="add-actions">
              <button type="submit" className="save-btn" disabled={Boolean(problem) || saving}>
                {saving ? "Adding…" : "Add to Splitwise"}
              </button>
            </div>
          </form>
        )}
      </div>
    </>
  );
}
