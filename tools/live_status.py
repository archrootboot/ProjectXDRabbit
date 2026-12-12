"""
live_status.py
──────────────
Lightweight, thread-safe live status store for running emulators.
Zero imports from des_cap / watch / campaign to prevent circular imports.
"""

import os
import subprocess
import threading
import time

_lock = threading.Lock()
_status_map: dict[str, dict] = {}

DEFAULT_STALE_SECONDS = 60


def update_status(udid: str, state: str, detail: str = "", points: str | None = None) -> None:
    """Update the latest live activity for an emulator thread."""
    with _lock:
        entry = _status_map.get(udid, {})
        if points is None:
            points = entry.get("points")
        _status_map[udid] = {
            "state": state,
            "detail": detail,
            "points": points,
            "updated_at": time.time(),
        }


def get_status_interval(default: int = 10) -> int:
    """Read STATUS_CHECK_INTERVAL from environment (seconds, min 1)."""
    raw = os.getenv("STATUS_CHECK_INTERVAL", "").strip()
    if raw.isdigit():
        return max(1, int(raw))
    return default


def get_adb_states() -> dict[str, str]:
    """
    Query `adb devices` and return {udid: state} (e.g. 'device', 'offline', 'unauthorized').
    Returns {} if adb is unavailable or fails.
    """
    states: dict[str, str] = {}
    try:
        result = subprocess.run(
            ["adb", "devices"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        for line in result.stdout.strip().splitlines()[1:]:
            parts = line.strip().split()
            if len(parts) >= 2:
                states[parts[0]] = parts[1]
    except Exception:
        pass
    return states


def get_live_snapshot(threads: dict, pause_events: dict | None = None) -> list[dict]:
    """
    Build a combined live status list for all tracked emulators using:
      - Python thread liveness
      - pause_event state
      - ADB connection state
      - latest activity from _status_map + stale detection
    """
    adb_states = get_adb_states()
    now = time.time()

    with _lock:
        status_copy = {k: dict(v) for k, v in _status_map.items()}

    rows: list[dict] = []
    for udid in sorted(threads.keys()):
        thread = threads[udid]
        alive = bool(thread and thread.is_alive())
        paused = bool(pause_events and pause_events.get(udid) and pause_events[udid].is_set())

        if not alive:
            thread_state = "stopped"
        elif paused:
            thread_state = "paused"
        else:
            thread_state = "running"

        raw_adb = adb_states.get(udid)
        if raw_adb == "device":
            adb_state = "online"
        elif raw_adb:
            adb_state = raw_adb
        else:
            adb_state = "disconnected"

        info = status_copy.get(udid, {})
        updated_at = info.get("updated_at")
        age_seconds = int(now - updated_at) if updated_at else None
        stalled = (
            thread_state == "running"
            and age_seconds is not None
            and age_seconds > DEFAULT_STALE_SECONDS
        )

        rows.append({
            "udid": udid,
            "thread_state": thread_state,
            "adb_state": adb_state,
            "activity": info.get("state", "starting" if alive else "stopped"),
            "detail": info.get("detail", ""),
            "points": info.get("points"),
            "age_seconds": age_seconds,
            "stalled": stalled,
        })

    return rows
