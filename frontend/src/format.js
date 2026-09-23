const inr = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  maximumFractionDigits: 2,
});
const inrWhole = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  maximumFractionDigits: 0,
});

export const formatINR = (v) => inr.format(v ?? 0);
export const formatINRWhole = (v) => inrWhole.format(v ?? 0);

export function formatMonth(ym) {
  const [y, m] = ym.split("-").map(Number);
  return new Date(y, m - 1, 1).toLocaleDateString("en-IN", {
    month: "short",
    year: "numeric",
  });
}

export function formatDay(iso) {
  if (!iso) return "—";
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-IN", {
    day: "numeric",
    month: "short",
  });
}

export const currentMonth = () => new Date().toISOString().slice(0, 7);

/** Today as YYYY-MM-DD in local time (not UTC, which can be yesterday here). */
export function today() {
  const d = new Date();
  const local = new Date(d.getTime() - d.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 10);
}

/** "9:15 pm" from an epoch-ms timestamp, for the offline snapshot banner. */
export function formatClockTime(epochMs) {
  if (!epochMs) return "";
  return new Date(Number(epochMs)).toLocaleTimeString("en-IN", {
    hour: "numeric",
    minute: "2-digit",
  });
}

/** "13 Sep, 12:30 pm" from a local ISO timestamp, for "last synced" lines. */
export function formatStamp(iso) {
  if (!iso) return "";
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) return "";
  return when.toLocaleString("en-IN", {
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  });
}
