"""Every dashboard read must survive the Mac being asleep.

This file exists because of a real bug: `/api/instruments` was added to the API
and the dashboard's loader, but never to the service worker's cacheable list.
With the Mac off it was the one request that couldn't be served from cache, and
because the loader used `Promise.all` that single rejection discarded the other
five results — the phone showed a correct "showing data from 7:20 AM" banner
above a dashboard of zeros.

The loader now degrades per-endpoint, but a gap here still silently costs that
endpoint's data offline, so the two lists are pinned together below.
"""
import re
from pathlib import Path

from backend.config import PROJECT_ROOT

APP = PROJECT_ROOT / "backend" / "app.py"
SW = PROJECT_ROOT / "frontend" / "public" / "sw.js"
LOADER = PROJECT_ROOT / "frontend" / "src" / "App.jsx"
CLIENT = PROJECT_ROOT / "frontend" / "src" / "api.js"

# Reads deliberately kept off the network-first cache, with the reason.
NEVER_CACHED = {
    "/api/export.csv",   # a file download; a stale copy would be worse than none
    # Only the Split window reads it, and splitting needs the app reachable anyway;
    # a cached member list offline would open a window whose Save can't work.
    "/api/splitwise/groups",
}


def _get_routes():
    return set(re.findall(r'@app\.get\("(/api/[^"]+)"\)', APP.read_text()))


def _cacheable():
    block = re.search(r"const CACHEABLE_API = \[(.*?)\];", SW.read_text(), re.S)
    assert block, "CACHEABLE_API not found in sw.js — was it renamed?"
    return set(re.findall(r'"([^"]+)"', block.group(1)))


def test_every_get_route_is_cached_or_deliberately_excluded():
    uncovered = _get_routes() - _cacheable() - NEVER_CACHED

    assert not uncovered, (
        f"{sorted(uncovered)} can't be served offline. Add each to CACHEABLE_API "
        f"in frontend/public/sw.js, or to NEVER_CACHED here with a reason."
    )


def test_the_cache_list_has_no_dead_entries():
    """A path that no longer exists is cache the phone can never fill."""
    stale = _cacheable() - _get_routes()

    assert not stale, f"{sorted(stale)} is cached but no route serves it"


def _client_paths():
    """Map each exported getter in api.js to the path it fetches.

    Read from the source rather than guessed from the name, so helpers that
    don't fetch anything — getSnapshotAge — simply aren't in the map.
    """
    # The path class has to allow "/" — a nested route like /splitwise/ledger
    # otherwise resolves to /splitwise and looks uncached when it isn't. "?" stays
    # out of it deliberately, so /transactions?month=... still resolves cleanly.
    pattern = r"export const (get\w+)\s*=\s*\([^)]*\)\s*=>\s*request\(\s*[`\"']/([\w./]+)"
    return {name: f"/api/{path}" for name, path in
            re.findall(pattern, CLIENT.read_text())}


def test_the_loader_only_calls_cacheable_endpoints():
    """Whatever refresh() fetches on load has to be available offline."""
    body = re.search(r"const refresh = useCallback\(async \(\) => \{(.*?)\n  \}, \[month\]\);",
                     LOADER.read_text(), re.S)
    assert body, "refresh() not found in App.jsx — was it renamed?"

    by_name = _client_paths()
    called = set(re.findall(r"api\.(get[A-Za-z]+)\(", body.group(1)))
    paths = {by_name[name] for name in called if name in by_name}
    assert len(paths) >= 5, f"only resolved {paths} — did api.js change shape?"

    uncached = paths - _cacheable()
    assert not uncached, f"refresh() loads {sorted(uncached)}, which isn't cached offline"


def test_the_loader_does_not_use_promise_all():
    """Promise.all makes the load all-or-nothing: one uncached endpoint blanks
    the entire dashboard. allSettled lets each read stand or fall alone."""
    body = LOADER.read_text()

    assert "Promise.allSettled" in body
    assert "await Promise.all(" not in body
