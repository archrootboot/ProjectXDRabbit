from appium import webdriver
from appium.options.android import UiAutomator2Options
from appium.webdriver.common.appiumby import AppiumBy
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import threading
import time
import tools.grabber as grabber
import tools.watch as watch
import tools.appium_manager as appium_manager
import tools.frida_manager as frida_manager
import tools.live_status as live_status
import logger
import os
from dotenv import load_dotenv

# Shared across all emulator threads — ensures only one emulator at a time
# goes through the find-video → click-play window.
play_lock = None

# ── Frida sessions: udid → frida.core.Session ────────────────────────────────
_frida_sessions: dict = {}


def build_options(udid, system_port):
    options = UiAutomator2Options()
    options.platform_name = "Android"
    options.udid = udid
    options.app_package = os.getenv("APP_PACKAGE")
    options.app_activity = os.getenv("APP_MAIN_ACTIVITY")
    options.no_reset = True
    options.full_reset = False
    options.new_command_timeout = int(os.getenv("NEW_COMMAND_TIMEOUT"))
    options.adb_exec_timeout = int(os.getenv("ADB_EXEC_TIMEOUT", 60000))
    options.uiautomator2_server_launch_timeout = int(os.getenv("UIAUTOMATOR2_SERVER_LAUNCH_TIMEOUT", 60000))
    options.set_capability("systemPort", system_port)
    return options


def get_click_timeout(num_emulators):
    """Scale the WebDriverWait timeout based on how many emulators are running."""
    base = 30
    per_extra = 3
    return base + max(0, num_emulators - 1) * per_extra


def run_emulator(udid, system_port, stop_event, drivers, pause_events, paused_ack_events, play_lock=None):
    driver = None
    try:
        live_status.update_status(udid, "connecting", f"systemPort {system_port}")
        # ── connect to Appium, auto-restart if it is not running ──────────
        try:
            driver = webdriver.Remote(webdriver_url, options=build_options(udid, system_port))
        except Exception as conn_err:
            if appium_manager.is_appium_connection_error(conn_err):
                # ── Appium server is down — revive it then retry ──────────
                logger.log(f"[{udid}] ✗ Appium connection failed — attempting auto-restart...")
                appium_port = int(os.getenv("APPIUM_PORT", "4723"))
                restarted = appium_manager.ensure_appium_running(
                    port=appium_port,
                    max_wait=int(os.getenv("APPIUM_START_TIMEOUT", "30"))
                )
                if not restarted:
                    raise RuntimeError(
                        f"[{udid}] Appium could not be started on port {appium_port}."
                    ) from conn_err
                logger.log(f"[{udid}] → Retrying driver connection after Appium restart...")
                driver = webdriver.Remote(webdriver_url, options=build_options(udid, system_port))

            elif appium_manager.is_system_port_busy_error(conn_err):
                # ── UiAutomator2 systemPort is held by a stale process ────
                logger.log(f"[{udid}] ✗ systemPort {system_port} is busy — freeing port and retrying...")
                freed = appium_manager.ensure_system_port_free(system_port)
                if not freed:
                    raise RuntimeError(
                        f"[{udid}] Could not free systemPort {system_port}."
                    ) from conn_err
                logger.log(f"[{udid}] → Retrying driver connection after freeing systemPort {system_port}...")
                driver = webdriver.Remote(webdriver_url, options=build_options(udid, system_port))

            else:
                raise
        drivers[udid] = driver
        live_status.update_status(udid, "opening app", "connected")
        logger.log(f"✓ {udid} connected (systemPort: {system_port})")

        # ── open app with retry ──
        logger.log(f"→ Opening app on {udid}...")
        for attempt in range(3):
            try:
                driver.activate_app(os.getenv("APP_PACKAGE"))
                logger.log(f"✓ App opened on {udid}")
                break
            except Exception as e:
                logger.log(f"⚠ [{udid}] Attempt {attempt + 1}/3 failed to open app: {e}")
                time.sleep(3)
        else:
            raise Exception(f"[{udid}] Failed to open app after 3 attempts")

        # ── wait for app to load before clicking ──
        time.sleep(5)

        # ── Frida: push server + attach hook ─────────────────────────────
        if os.getenv("FRIDA_ENABLED", "false").lower() == "true":
            frida_manager.push_and_start(udid)
            time.sleep(2)   # let frida-server bind before attaching
            session = frida_manager.attach_hook(udid, os.getenv("APP_PACKAGE"))
            if session:
                _frida_sessions[udid] = session
        # ─────────────────────────────────────────────────────────────────

        # ── scale timeout based on number of active emulators ──
        click_timeout = get_click_timeout(len(drivers))
        logger.log(f"[{udid}] → Using click timeout: {click_timeout}s (emulators: {len(drivers)})")
        wait = WebDriverWait(driver, click_timeout)

        # ── click element after app opens with retry ──
        logger.log(f"→ wait 10s before click element on {udid}...")
        time.sleep(10)
        for attempt in range(5):
            try:
                element = wait.until(EC.element_to_be_clickable(
                    (AppiumBy.ID, "com.view.ytrabbit:id/textView4df")
                ))
                element.click()
                logger.log(f"✓ Element clicked on {udid}")
                break
            except Exception as e:
                logger.log(f"⚠ [{udid}] Attempt {attempt + 1}/5 failed to click element: {e}")
                time.sleep(10)
        else:
            raise Exception(f"[{udid}] Failed to click element after 5 attempts")

        watch.watch_video(
            driver, udid, stop_event,
            pause_events.get(udid),
            paused_ack_events.get(udid),
            play_lock
        )

    except Exception as e:
        live_status.update_status(udid, "error", str(e)[:60])
        logger.log(f"✗ Error with {udid}: {e}")
    finally:
        live_status.update_status(udid, "stopped", "disconnected")
        # ── Detach Frida hook before closing driver ──────────────────────
        frida_manager.detach(_frida_sessions.pop(udid, None))
        frida_manager.detach_device(udid)
        # ─────────────────────────────────────────────────────────────────
        if driver is not None:
            try:
                driver.quit()
                logger.log(f"✓ {udid} disconnected")
            except Exception:
                pass


# ── Thread control functions ──────────────────────────────────────────

def stop_one(udid, threads, stop_events, drivers):
    if udid in stop_events:
        if udid in drivers:
            if threads[udid].is_alive():
                try:
                    logger.log(f"→ Closing app on {udid}...")
                    drivers[udid].terminate_app(os.getenv("APP_PACKAGE"))
                except Exception as e:
                    logger.log(f"⚠ Could not close app on {udid}: {e}")
            else:
                logger.log(f"→ {udid} already stopped, skipping app close.")

        stop_events[udid].set()

        logger.log(f"→ Waiting for {udid} thread to stop...")
        threads[udid].join(timeout=15)

        if threads[udid].is_alive():
            logger.log(f"⚠ {udid} thread did not stop cleanly within timeout.")
        else:
            logger.log(f"✓ {udid} stopped cleanly.")
    else:
        logger.log(f"✗ {udid} not found.")


def stop_all(threads, stop_events, drivers):
    for udid in stop_events:
        if udid in drivers:
            if udid in threads and threads[udid].is_alive():
                try:
                    logger.log(f"→ Closing app on {udid}...")
                    drivers[udid].terminate_app(os.getenv("APP_PACKAGE"))
                except Exception as e:
                    logger.log(f"⚠ Could not close app on {udid}: {e}")
            else:
                logger.log(f"→ {udid} already stopped, skipping app close.")

    for event in stop_events.values():
        event.set()

    for udid, thread in threads.items():
        thread.join(timeout=15)
        if thread.is_alive():
            logger.log(f"⚠ {udid} thread did not stop cleanly within timeout.")
        else:
            logger.log(f"✓ {udid} stopped cleanly.")

    logger.log("All emulators stopped.")


def get_status(threads):
    status = {}
    for udid, thread in threads.items():
        status[udid] = "running" if thread.is_alive() else "stopped"
    return status


# ── Add New Emulators ─────────────────────────────────────────────────

def add_new_emulators(existing_threads, existing_stop_events, existing_drivers,
                      existing_pause_events, existing_paused_ack_events):
    emulators = grabber.get_emulator_list()

    if not emulators:
        logger.log("✗ No emulators found via ADB.")
        return {}, {}, {}, {}, {}

    new_stop_events       = {}
    new_threads           = {}
    new_drivers           = {}
    new_pause_events      = {}
    new_paused_ack_events = {}

    for i, (udid, sys_port) in enumerate(emulators):
        if udid in existing_threads and existing_threads[udid].is_alive():
            logger.log(f"→ {udid} already running, skipping.")
            continue

        logger.log(f"→ New emulator detected: {udid}")
        stop_event       = threading.Event()
        pause_event      = threading.Event()
        paused_ack_event = threading.Event()
        new_stop_events[udid]       = stop_event
        new_pause_events[udid]      = pause_event
        new_paused_ack_events[udid] = paused_ack_event

        merged_pause_events      = {**existing_pause_events,      **new_pause_events}
        merged_paused_ack_events = {**existing_paused_ack_events, **new_paused_ack_events}

        thread = threading.Thread(
            target=run_emulator,
            args=(udid, sys_port, stop_event, existing_drivers,
                  merged_pause_events, merged_paused_ack_events, play_lock)
        )
        new_threads[udid] = thread
        thread.start()
        logger.log(f"→ Thread started for {udid}")

        if i < len(emulators) - 1:
            logger.log(f"→ Waiting 10s before next thread...")
            time.sleep(10)

    return new_threads, new_stop_events, new_drivers, new_pause_events, new_paused_ack_events


# ── Main ──────────────────────────────────────────────────────────────

def main_pro():
    load_dotenv()
    global webdriver_url, play_lock
    webdriver_url = os.getenv("WEBDRIVER_URL")
    play_lock = threading.Lock()
    logger.log("✓ play_lock created — emulators will take turns clicking play.")

    if not webdriver_url:
        logger.log("✗ WEBDRIVER_URL not set in .env file.")
        return {}, {}, {}, {}

    emulators = grabber.get_emulator_list()

    if not emulators:
        logger.log("✗ No emulators found. Aborting.")
        return {}, {}, {}, {}

    stop_events       = {}
    threads           = {}
    drivers           = {}
    pause_events      = {}
    paused_ack_events = {}

    # ── create all events first so threads share the same dict references ──
    for udid, _ in emulators:
        stop_events[udid]       = threading.Event()
        pause_events[udid]      = threading.Event()
        paused_ack_events[udid] = threading.Event()

    for i, (udid, sys_port) in enumerate(emulators):
        thread = threading.Thread(
            target=run_emulator,
            args=(udid, sys_port, stop_events[udid], drivers,
                  pause_events, paused_ack_events, play_lock)
        )
        threads[udid] = thread
        thread.start()
        logger.log(f"→ Thread started for {udid}")

        if i < len(emulators) - 1:
            logger.log(f"→ Waiting 10s before next thread...")
            time.sleep(10)

    return threads, stop_events, drivers, pause_events, paused_ack_events


if __name__ == "__main__":
    main_pro()
