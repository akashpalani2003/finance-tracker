/** Stamp the built service worker with a cache name derived from the bundle.
 *
 * A browser only reinstalls a service worker when the *file* changes. With a
 * hand-written version string that means every release depends on remembering
 * to bump it — and forgetting is silent and nasty: `activate` only deletes
 * caches whose name differs, so the old shell survives, and since Vite's
 * filenames are content-hashed the cached index.html points at a bundle that
 * no longer exists. The fetch 404s, the worker falls back to its cached copy,
 * and the app quietly keeps serving the previous version forever.
 *
 * Deriving the name from the asset filenames makes sw.js change exactly when
 * the app does, so the install/activate cycle runs and purges the old cache.
 */
import { createHash } from "node:crypto";
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const dist = join(dirname(fileURLToPath(import.meta.url)), "..", "dist");
const assets = readdirSync(join(dist, "assets")).sort().join("|");
const stamp = createHash("sha256").update(assets).digest("hex").slice(0, 12);

const swPath = join(dist, "sw.js");
const source = readFileSync(swPath, "utf8");
const stamped = source.replace(/const CACHE = "[^"]*";/, `const CACHE = "finance-tracker-${stamp}";`);

if (stamped === source) {
  console.error("stamp-sw: no CACHE constant found in dist/sw.js — did it get renamed?");
  process.exit(1);
}

writeFileSync(swPath, stamped);
console.log(`stamp-sw: cache name -> finance-tracker-${stamp}`);
