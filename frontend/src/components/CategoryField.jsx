import { useEffect, useRef, useState } from "react";

const NEW_CATEGORY = "__new__";

/** Category picker with an inline "new category" input.
 *
 * Two faults in the hand-rolled copies this replaces, both of which made naming
 * a category look broken:
 *
 * - A value that isn't in `categories` — which is exactly what a category you
 *   just typed is — still needs to be an <option>. Without one the browser
 *   silently resolves the select back to "none", so the name disappeared the
 *   moment it was entered.
 * - Naming went through `window.prompt`, which is unreliable in an installed
 *   PWA and awkward on a phone. It's an inline field now: Enter or tapping away
 *   confirms, Escape or ✕ backs out.
 */
export default function CategoryField({
  value,
  categories,
  onChange,
  id,
  className,
  placeholder = "— tag it —",
}) {
  const [naming, setNaming] = useState(false);
  const [draft, setDraft] = useState("");
  const inputRef = useRef(null);

  useEffect(() => {
    if (naming) inputRef.current?.focus();
  }, [naming]);

  // Keep a freshly typed category selectable until the server's list catches up.
  const options = value && !categories.includes(value) ? [value, ...categories] : categories;

  const close = () => {
    setDraft("");
    setNaming(false);
  };

  const commit = () => {
    const name = draft.trim();
    if (name) onChange(name);
    close();
  };

  if (naming) {
    return (
      <div className="category-new">
        <input
          ref={inputRef}
          className="category-new-input"
          placeholder="New category name"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          // Tapping away confirms, which is what the phone keyboard's Done does.
          onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              commit();
            } else if (e.key === "Escape") {
              close();
            }
          }}
        />
        <button
          type="button"
          className="category-new-cancel"
          // Fires before blur, so backing out doesn't commit on the way past.
          onMouseDown={(e) => e.preventDefault()}
          onClick={close}
          aria-label="Cancel new category"
        >
          ✕
        </button>
      </div>
    );
  }

  return (
    <select
      id={id}
      className={className ?? `category-select ${value ? "" : "empty"}`}
      value={value ?? ""}
      onChange={(e) => {
        if (e.target.value === NEW_CATEGORY) setNaming(true);
        else onChange(e.target.value || null);
      }}
    >
      <option value="">{placeholder}</option>
      {options.map((c) => (
        <option key={c} value={c}>
          {c}
        </option>
      ))}
      <option value={NEW_CATEGORY}>＋ New category…</option>
    </select>
  );
}
