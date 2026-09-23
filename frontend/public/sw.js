// Network-first service worker with a labelled offline snapshot.
//
// The dashboard must never quietly show stale figures, so every request goes to
// the network first. But a phone whose Mac is asleep should still be usable, so
// successful GETs are kept and replayed only when the network fails — and those
// replies are tagged X-From-Cache so the app can say plainly that it's showing
// old data rather than pretending it's live.
// Replaced at build time by scripts/stamp-sw.mjs with a hash of the built asset
// filenames, so this file changes whenever the app does. That's what makes the
// browser reinstall the worker and drop the previous cache — a hand-bumped
// version silently strands users on an old bundle when someone forgets it.
const CACHE = "finance-tracker-dev";
const SHELL = ["/", "/index.html", "/manifest.webmanifest", "/icon-192.png", "/icon-512.png"];

// Reads worth keeping. /categories, /merchants, /instruments and /recurring
// matter as much as the transaction list: without them the offline entry form
// loses its category list, merchant autocomplete, fund names and recurring
// chips — most of what makes it quick.
//
// Every GET the dashboard makes on load belongs here. One missing entry used to
// blank the whole dashboard offline, because the load was all-or-nothing; the
// loader in App.jsx now degrades per-endpoint, but a gap here still costs you
// that endpoint's data, so keep this in step with refresh().
const CACHEABLE_API = [
  "/api/transactions",
  "/api/splitwise/ledger",
  "/api/stats",
  "/api/categories",
  "/api/merchants",
  "/api/instruments",
  "/api/recurring",
];

// Must be comfortably under the 5s AbortController in api.js. A sleeping Mac
// never answers, so without this the app's abort cancels the whole request —
// including this worker's fallback to cache — and the snapshot never loads.
const NETWORK_TIMEOUT_MS = 3000;

/** fetch() that gives up early so the cache fallback still has time to run. */
function fetchWithTimeout(request) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("network timeout")), NETWORK_TIMEOUT_MS);
    fetch(request).then(
      (response) => { clearTimeout(timer); resolve(response); },
      (error) => { clearTimeout(timer); reject(error); }
    );
  });
}

const isCacheableApi = (pathname) => CACHEABLE_API.some((p) => pathname === p || pathname.startsWith(`${p}?`));

/** Precache the shell *and* the hashed JS/CSS bundles.
 *
 * index.html alone is useless offline — without its bundle the page loads to a
 * blank screen. The bundle filenames carry a content hash that changes on every
 * build, so they're discovered by reading index.html rather than hard-coded,
 * which would silently rot on the next rebuild.
 */
async function precache() {
  const cache = await caches.open(CACHE);
  let assets = [];
  try {
    const html = await (await fetch("/index.html", { cache: "reload" })).text();
    assets = [...html.matchAll(/(?:src|href)="(\/assets\/[^"]+)"/g)].map((m) => m[1]);
  } catch (e) {
    // Couldn't read index.html; fall back to the shell and let the fetch
    // handler cache bundles opportunistically.
  }
  await cache.addAll([...SHELL, ...assets]);
}

self.addEventListener("install", (event) => {
  event.waitUntil(precache().then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

/** Re-wrap a cached response so the app can tell it apart from a live one. */
async function taggedCacheHit(request) {
  const hit = await caches.match(request);
  if (!hit) return null;
  const headers = new Headers(hit.headers);
  headers.set("X-From-Cache", headers.get("X-Cached-At") ?? "0");
  return new Response(await hit.blob(), {
    status: hit.status,
    statusText: hit.statusText,
    headers,
  });
}

async function cacheWithTimestamp(request, response) {
  const headers = new Headers(response.headers);
  headers.set("X-Cached-At", String(Date.now()));
  const stamped = new Response(await response.clone().blob(), {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
  const cache = await caches.open(CACHE);
  await cache.put(request, stamped);
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;   // POST/PATCH/DELETE always go to the network

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  const apiRequest = url.pathname.startsWith("/api/");
  if (apiRequest && !isCacheableApi(url.pathname)) {
    event.respondWith(fetch(request));
    return;
  }

  event.respondWith(
    fetchWithTimeout(request)
      .then((response) => {
        if (response.ok) {
          cacheWithTimestamp(request, response);
        }
        return response;
      })
      .catch(async () => {
        const hit = await taggedCacheHit(request);
        if (hit) return hit;
        // Never fall back to the app shell for API calls — the caller must see
        // the failure and queue, not receive HTML where JSON was expected.
        if (apiRequest) throw new Error("offline and nothing cached");
        return caches.match("/index.html");
      })
  );
});
