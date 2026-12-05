"""
frida_manager.py
~~~~~~~~~~~~~~~~
Manages Frida server lifecycle and hook attachment per emulator.

Uses the frida CLI (subprocess) with '-D <udid>' for attaching — this
correctly targets each individual emulator (essential for 2..50 emulators)
and enables the Java/ART bridge on LDPlayer emulators.

Usage (called from des_cap.py / watch.py):
    import tools.frida_manager as frida_manager

    # 1. After app opens on emulator:
    frida_manager.push_and_start(udid)
    proc = frida_manager.attach_hook(udid, app_package)

    # 2. After app restart inside watch.py:
    frida_manager.reattach_if_enabled(udid, app_package)

    # 3. On stop:
    frida_manager.detach_device(udid)
"""

import os
import shutil
import subprocess
import sys
import threading
import time
import logger
from dotenv import load_dotenv

load_dotenv()

# ── Paths ────────────────────────────────────────────────────────────────────
_BASE_DIR           = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FRIDA_DIR          = os.path.join(_BASE_DIR, "frida")
FRIDA_SERVER_LOCAL  = os.path.join(_FRIDA_DIR, "frida-server")
HOOK_SCRIPT_PATH    = os.path.join(_FRIDA_DIR, "frida_hook_ytrabbit.js")
FRIDA_SERVER_REMOTE = "/data/local/tmp/frida-server"

# ── Per-device locks & active subprocess tracking (thread-safe for 50+ emulators)
_locks_guard  = threading.Lock()
_device_locks: dict[str, threading.Lock] = {}
_active_procs: dict[str, subprocess.Popen] = {}


def _get_device_lock(udid: str) -> threading.Lock:
    with _locks_guard:
        if udid not in _device_locks:
            _device_locks[udid] = threading.Lock()
        return _device_locks[udid]


def _get_frida_executable() -> str | None:
    """Resolve frida CLI executable from the active Python env, project .venv, or PATH."""
    search_dirs = [
        os.path.dirname(sys.executable),
        os.path.join(_BASE_DIR, ".venv", "Scripts"),
        os.path.join(_BASE_DIR, "venv", "Scripts"),
    ]
    for d in search_dirs:
        for name in ("frida.exe", "frida"):
            candidate = os.path.join(d, name)
            if os.path.isfile(candidate):
                return candidate
    return shutil.which("frida")


def _adb(udid: str, *args, timeout: int = 15) -> subprocess.CompletedProcess:
    """Run an adb command against a specific emulator."""
    cmd = ["adb", "-s", udid] + list(args)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def is_server_running(udid: str) -> bool:
    """Return True if frida-server process is alive on the emulator."""
    try:
        res = _adb(udid, "shell", "pidof frida-server", timeout=8)
        if res.stdout.strip():
            return True
        # Fallback for older Android without toybox pidof
        res2 = _adb(udid, "shell", "ps -ef | grep '[f]rida-server'", timeout=8)
        return bool(res2.stdout.strip())
    except Exception:
        return False


def _detect_root_prefix(udid: str) -> str | None:
    """
    Determine how to run a root command on this emulator without 'adb root'.
    Returns "" (already root), "su -c", "su 0", or None if root is unavailable.
    """
    try:
        uid_res = _adb(udid, "shell", "id -u", timeout=8)
        if uid_res.stdout.strip() == "0":
            return ""
    except Exception:
        pass

    for prefix in ("su -c", "su 0"):
        try:
            test = _adb(udid, "shell", f"{prefix} 'id -u'" if prefix == "su -c" else f"{prefix} id -u", timeout=8)
            if "0" in test.stdout.split():
                return prefix
        except Exception:
            continue

    return None


def push_and_start(udid: str) -> bool:
    """
    Push frida-server binary to emulator (if missing or size mismatch) and start it.
    Thread-safe per emulator (independent emulators do not block each other).
    Returns True on success, False on failure.
    """
    lock = _get_device_lock(udid)
    with lock:
        if is_server_running(udid):
            logger.log(f"[{udid}] ✔ frida-server already running")
            return True

        if not os.path.isfile(FRIDA_SERVER_LOCAL):
            logger.log(f"[{udid}] ✗ frida-server binary not found at {FRIDA_SERVER_LOCAL}")
            return False

        local_size = os.path.getsize(FRIDA_SERVER_LOCAL)

        # ── Check if binary exists on device with matching size ───────────
        check = _adb(udid, "shell", f"stat -c%s {FRIDA_SERVER_REMOTE} 2>/dev/null", timeout=10)
        remote_size_str = check.stdout.strip()
        needs_push = (not remote_size_str.isdigit()) or (int(remote_size_str) != local_size)

        if needs_push:
            logger.log(f"[{udid}] → Pushing frida-server to device...")
            push = _adb(udid, "push", FRIDA_SERVER_LOCAL, FRIDA_SERVER_REMOTE, timeout=60)
            if push.returncode != 0:
                logger.log(f"[{udid}] ✗ adb push failed: {push.stderr.strip()}")
                return False
            logger.log(f"[{udid}] ✔ frida-server pushed")

        # Always ensure executable permission (even if file pre-existed on cloned VM)
        _adb(udid, "shell", f"chmod 755 {FRIDA_SERVER_REMOTE}", timeout=8)

        # ── Detect root method (NOTE: never run 'adb root' on LDPlayer) ──
        root_prefix = _detect_root_prefix(udid)
        if root_prefix is None:
            logger.log(
                f"[{udid}] ✗ Root (su) is not available on this emulator! "
                "Enable Root permission in LDPlayer Settings -> Other."
            )
            return False

        # Launch frida-server detached (-D daemonizes frida-server; fallback to nohup &)
        inner_cmd = f"nohup {FRIDA_SERVER_REMOTE} </dev/null >/dev/null 2>&1 &"
        if root_prefix == "":
            shell_cmd = inner_cmd
        elif root_prefix == "su -c":
            shell_cmd = f"su -c '{inner_cmd}'"
        else:
            shell_cmd = f"su 0 sh -c '{inner_cmd}'"

        subprocess.Popen(
            ["adb", "-s", udid, "shell", shell_cmd],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        # Wait up to 10s for server to bind
        for _ in range(20):
            time.sleep(0.5)
            if is_server_running(udid):
                logger.log(f"[{udid}] ✔ frida-server started (root)")
                return True

        logger.log(f"[{udid}] ✗ frida-server did not start in time")
        return False


def _get_app_pid(udid: str, app_package: str) -> str | None:
    """Get exact PID of the running app process via adb."""
    try:
        res = _adb(udid, "shell", f"pidof {app_package}", timeout=8)
        pids = res.stdout.strip().split()
        if pids and pids[0].isdigit():
            return pids[0]

        # Fallback: exact process-name match from ps -ef (last column == app_package)
        res2 = _adb(udid, "shell", "ps -ef", timeout=8)
        for line in res2.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[-1] == app_package and parts[1].isdigit():
                return parts[1]
    except Exception:
        pass
    return None


def attach_hook(udid: str, app_package: str, retries: int = 3) -> subprocess.Popen | None:
    """
    Attach Frida hook to the running app on this specific emulator using '-D <udid>'.
    Runs 'frida -D <udid> -p <PID> -l <script> -q -t inf' as a background subprocess.

    Returns subprocess.Popen on success, None on failure.
    """
    if not os.path.isfile(HOOK_SCRIPT_PATH):
        logger.log(f"[{udid}] ✗ Hook script not found: {HOOK_SCRIPT_PATH}")
        return None

    frida_exe = _get_frida_executable()
    if not frida_exe:
        logger.log(f"[{udid}] ✗ 'frida' CLI not found in venv or PATH — run: pip install frida-tools")
        return None

    # Ensure previous dead/old Frida subprocess for this udid is cleaned up
    detach_device(udid)

    log_name = f"frida_live_{udid.replace(':', '_')}.txt"
    log_path = os.path.join(_FRIDA_DIR, log_name)

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    for attempt in range(1, retries + 1):
        if not is_server_running(udid):
            logger.log(f"[{udid}] ⚠ frida-server not running (attempt {attempt}/{retries}) — starting...")
            if not push_and_start(udid):
                time.sleep(2)
                continue

        pid = _get_app_pid(udid, app_package)
        if not pid:
            logger.log(f"[{udid}] ✗ App '{app_package}' not running (attempt {attempt}/{retries})")
            time.sleep(3)
            continue

        cmd = [
            frida_exe,
            "-D", udid,         # target THIS exact emulator (never -U!)
            "-p", pid,
            "-l", HOOK_SCRIPT_PATH,
            "-q",
            "-t", "inf",        # stay attached indefinitely
        ]

        try:
            with open(log_path, "w", encoding="utf-8") as log_f:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=log_f,
                    stderr=log_f,
                    env=env,
                )

            # Wait 3s and confirm process is still alive (not exited/crashed)
            time.sleep(3)
            if proc.poll() is None:
                with _locks_guard:
                    _active_procs[udid] = proc
                logger.log(f"[{udid}] ✔ Frida hooks live on PID {pid} (log: {log_name})")
                return proc

            err_tail = ""
            try:
                with open(log_path, "r", encoding="utf-8", errors="replace") as rf:
                    err_tail = rf.read().strip().splitlines()[-1] if os.path.getsize(log_path) else ""
            except Exception:
                pass
            logger.log(
                f"[{udid}] ✗ Frida process exited early (attempt {attempt}/{retries})"
                + (f": {err_tail}" if err_tail else "")
            )

        except Exception as e:
            logger.log(f"[{udid}] ✗ Frida attach error (attempt {attempt}/{retries}): {e}")

        time.sleep(2)

    logger.log(f"[{udid}] ✗ All Frida attach attempts failed — running WITHOUT hook")
    return None


def reattach_hook(udid: str, app_package: str, old_proc=None) -> subprocess.Popen | None:
    """Kill old Frida process and attach a fresh hook (e.g. after app restart)."""
    if old_proc is not None:
        detach(old_proc)
    detach_device(udid)
    time.sleep(1)
    return attach_hook(udid, app_package)


def reattach_if_enabled(udid: str, app_package: str | None = None) -> subprocess.Popen | None:
    """Re-attach Frida hook after an in-loop app restart if FRIDA_ENABLED=true."""
    if os.getenv("FRIDA_ENABLED", "false").lower() != "true":
        return None
    pkg = app_package or os.getenv("APP_PACKAGE", "")
    if not pkg:
        return None
    logger.log(f"[{udid}] → Re-attaching Frida hooks after app restart...")
    push_and_start(udid)
    time.sleep(1)
    return reattach_hook(udid, pkg)


def detach_device(udid: str) -> None:
    """Safely terminate any tracked Frida subprocess for this udid."""
    with _locks_guard:
        proc = _active_procs.pop(udid, None)
    detach(proc)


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
