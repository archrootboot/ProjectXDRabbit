"""
frida_manager.py
~~~~~~~~~~~~~~~~
Manages Frida server lifecycle and hook attachment per emulator.

Uses the frida CLI (subprocess) for attaching — this correctly enables
the Java/ART bridge on LDPlayer emulators where the Python API alone
does not expose the Java runtime.

Usage (called from des_cap.py):
    import tools.frida_manager as frida_manager

    # 1. After app opens on emulator:
    frida_manager.push_and_start(udid)
    proc = frida_manager.attach_hook(udid, app_package)
    frida_procs[udid] = proc

    # 2. On stop:
    frida_manager.detach(frida_procs.pop(udid, None))
"""

import subprocess
import os
import time
import threading
import logger
from dotenv import load_dotenv

load_dotenv()

# ── Paths ────────────────────────────────────────────────────────────────────
_BASE_DIR           = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FRIDA_DIR          = os.path.join(_BASE_DIR, "frida")
FRIDA_SERVER_LOCAL  = os.path.join(_FRIDA_DIR, "frida-server")
HOOK_SCRIPT_PATH    = os.path.join(_FRIDA_DIR, "frida_hook_ytrabbit.js")
FRIDA_SERVER_REMOTE = "/data/local/tmp/frida-server"

# ── Lock so two threads don't push/start simultaneously ───────────────────────
_start_lock = threading.Lock()


# ── Internal helper ──────────────────────────────────────────────────────────

def _adb(udid: str, *args) -> subprocess.CompletedProcess:
    """Run an adb command against a specific emulator."""
    cmd = ["adb", "-s", udid] + list(args)
    return subprocess.run(cmd, capture_output=True, text=True)


def is_server_running(udid: str) -> bool:
    """Return True if frida-server process is alive on the emulator."""
    result = _adb(udid, "shell", "pgrep -f frida-server")
    return bool(result.stdout.strip())


def push_and_start(udid: str) -> bool:
    """
    Push frida-server binary to emulator (if missing) and start it with su.
    Thread-safe — only one emulator starts the server at a time.
    Returns True on success, False on failure.
    """
    with _start_lock:
        if is_server_running(udid):
            logger.log(f"[{udid}] ✔ frida-server already running")
            return True

        # ── Check if binary exists on device ──────────────────────────────
        check = _adb(udid, "shell", f"ls {FRIDA_SERVER_REMOTE} 2>/dev/null")
        if not check.stdout.strip():
            if not os.path.isfile(FRIDA_SERVER_LOCAL):
                logger.log(f"[{udid}] ✗ frida-server binary not found at {FRIDA_SERVER_LOCAL}")
                return False
            logger.log(f"[{udid}] → Pushing frida-server to device...")
            push = _adb(udid, "push", FRIDA_SERVER_LOCAL, FRIDA_SERVER_REMOTE)
            if push.returncode != 0:
                logger.log(f"[{udid}] ✗ adb push failed: {push.stderr.strip()}")
                return False
            _adb(udid, "shell", f"chmod +x {FRIDA_SERVER_REMOTE}")
            logger.log(f"[{udid}] ✔ frida-server pushed")

        # ── Start server as root via su (LDPlayer) ────────────────────────
        # NOTE: Use 'su -c' on LDPlayer — do NOT run 'adb root' (breaks attach)
        subprocess.Popen(
            ["adb", "-s", udid, "shell",
             f"su -c 'nohup {FRIDA_SERVER_REMOTE} > /dev/null 2>&1 &'"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        # Wait up to 5s for server to bind
        for _ in range(10):
            time.sleep(0.5)
            if is_server_running(udid):
                logger.log(f"[{udid}] ✔ frida-server started (root)")
                return True

        logger.log(f"[{udid}] ✗ frida-server did not start in time")
        return False


def _get_app_pid(udid: str, app_package: str) -> str | None:
    """Get PID of a running app package via adb."""
    result = _adb(udid, "shell", f"pgrep -f {app_package}")
    pids = result.stdout.strip().split()
    return pids[0] if pids else None


def attach_hook(udid: str, app_package: str, retries: int = 3) -> subprocess.Popen | None:
    """
    Attach Frida hook to the running app on this emulator using the CLI.
    Runs 'frida -U -p <PID> -l <script> -q -t inf' as a background subprocess.

    Returns a subprocess.Popen on success (keep alive until stop), None on failure.
    """
    if not os.path.isfile(HOOK_SCRIPT_PATH):
        logger.log(f"[{udid}] ✗ Hook script not found: {HOOK_SCRIPT_PATH}")
        return None

    for attempt in range(1, retries + 1):
        pid = _get_app_pid(udid, app_package)
        if not pid:
            logger.log(f"[{udid}] ✗ App '{app_package}' not running (attempt {attempt}/{retries})")
            time.sleep(3)
            continue

        log_path = os.path.join(_FRIDA_DIR, f"frida_live_{udid.replace(':', '_')}.txt")

        cmd = [
            "frida",
            "-U",
            "-p", pid,
            "-l", HOOK_SCRIPT_PATH,
            "-q",
            "-t", "3600",       # stay alive for 1 hour per session
        ]

        try:
            with open(log_path, "w", encoding="utf-8") as log_f:
                proc = subprocess.Popen(
                    cmd,
                    stdout=log_f,
                    stderr=log_f,
                    text=True
                )

            # Wait 2s and confirm process is still alive (not crashed)
            time.sleep(2)
            if proc.poll() is None:
                logger.log(f"[{udid}] ✔ Frida hooks live on PID {pid} (log: frida_live_{udid.replace(':', '_')}.txt)")
                return proc
            else:
                logger.log(f"[{udid}] ✗ Frida process exited early (attempt {attempt}/{retries})")

        except FileNotFoundError:
            logger.log(f"[{udid}] ✗ 'frida' CLI not found in PATH — ensure Frida is installed")
            return None
        except Exception as e:
            logger.log(f"[{udid}] ✗ Frida attach error (attempt {attempt}/{retries}): {e}")

        time.sleep(2)

    logger.log(f"[{udid}] ✗ All Frida attach attempts failed — running WITHOUT hook")
    return None


def reattach_hook(udid: str, app_package: str, old_proc) -> subprocess.Popen | None:
    """
    Kill old Frida process and attach a fresh hook (e.g. after app restart).
    """
    detach(old_proc)
    time.sleep(1)
    return attach_hook(udid, app_package)


def detach(proc) -> None:
    """Safely terminate a Frida subprocess (no-op if None or already dead)."""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
