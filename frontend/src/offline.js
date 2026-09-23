/** Durable queue for transactions entered while the Mac was unreachable.
 *
 * IndexedDB rather than localStorage: it survives the PWA being closed and
 * killed, which is the whole point — an entry typed at a shop must still be
 * there tomorrow. No external dependency; this is a thin promise wrapper.
 *
 * Storage only. The retry logic lives in api.js so this module has no imports
 * and can't create a cycle.
 */
const DB_NAME = "finance-tracker";
const DB_VERSION = 1;
const STORE = "pending";

let dbPromise = null;

function openDB() {
  if (dbPromise) return dbPromise;
  dbPromise = new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE)) {
        db.createObjectStore(STORE, { keyPath: "client_id" });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
  return dbPromise;
}

async function tx(mode, run) {
  const db = await openDB();
  return new Promise((resolve, reject) => {
    const transaction = db.transaction(STORE, mode);
    const store = transaction.objectStore(STORE);
    let result;
    try {
      result = run(store);
    } catch (e) {
      reject(e);
      return;
    }
    transaction.oncomplete = () => resolve(result?.result ?? result);
    transaction.onerror = () => reject(transaction.error);
    transaction.onabort = () => reject(transaction.error);
  });
}

/** Queue an entry that couldn't reach the server. */
export async function enqueue(body) {
  const record = { ...body, queued_at: Date.now(), attempts: 0, last_error: null };
  await tx("readwrite", (store) => store.put(record));
  return record;
}

/** Everything still waiting, oldest first — replay order matters. */
export async function listPending() {
  const items = await tx("readonly", (store) => store.getAll());
  return (items ?? []).sort((a, b) => a.queued_at - b.queued_at);
}

export async function removePending(clientId) {
  await tx("readwrite", (store) => store.delete(clientId));
}

/** Record a failed attempt so a stuck entry can explain itself in the UI. */
export async function markAttempt(clientId, error) {
  const existing = await tx("readonly", (store) => store.get(clientId));
  if (!existing) return;
  await tx("readwrite", (store) =>
    store.put({ ...existing, attempts: (existing.attempts ?? 0) + 1, last_error: error })
  );
}

export async function countPending() {
  return (await listPending()).length;
}

export function isSupported() {
  return typeof indexedDB !== "undefined";
}
