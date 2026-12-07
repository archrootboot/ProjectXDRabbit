import math
import os
import time
from appium.webdriver.common.appiumby import AppiumBy
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import logger
import tools.yt_links_get as yt_links_get
import tools.appium_manager as appium_manager
import tools.frida_manager as frida_manager
import tools.live_status as live_status


def watch_video(driver, udid, stop_event, pause_event=None, paused_ack=None, play_lock=None):
    wait = WebDriverWait(driver, 15)
    consecutive_skips  = 0
    consecutive_errors = 0
    max_skips          = int(os.getenv("MAX_SKIPS", "10").strip())
    max_errors         = 3
    check_interval     = 5
    buffer_time        = 20

    # ── build skip hashes once per session ───────────────────────────
    skip_hashes = yt_links_get.build_skip_hashes()

    # ── load watch time filter from .env ──────────────────────────────
    watch_time_raw = os.getenv("WATCH_TIME_VALUES", "").strip()

    # ── point not updated error tracking (per emulator) ───────────────
    max_point_errors     = int(os.getenv("MAX_POINT_ERRORS", "10").strip())
    max_point_error_time = int(os.getenv("MAX_POINT_ERROR_TIME", "1800").strip())
    point_not_updated_count = 0
    point_error_start_time  = None

    # ── thread-lock state (acquired before play, released at video start) ──
    lock_held = False

    def get_delay_env(name, default=3.0):
        """Parse a non-negative float delay (seconds) from .env."""
        raw = os.getenv(name, "").strip()
        if not raw:
            return default
        try:
            val = float(raw)
        except ValueError:
            logger.log(f"[{udid}] ⚠ Invalid {name}='{raw}'. Using default {default:g}s.")
            return default
        if not math.isfinite(val) or val < 0:
            logger.log(f"[{udid}] ⚠ Invalid {name}='{raw}'. Using default {default:g}s.")
            return default
        return val

    def wait_step_delay(seconds, label):
        """Sleep for `seconds` (supports floats), exiting early if stop_event is set."""
        if seconds <= 0:
            return not stop_event.is_set()
        logger.log(f"[{udid}] ⏳ Waiting {seconds:g}s ({label})...")
        return not stop_event.wait(seconds)

    def release_play_lock(reason="video is playing"):
        """Release play_lock safely if currently held by this emulator."""
        nonlocal lock_held
        if play_lock is not None and lock_held:
            lock_held = False
            logger.log(f"[{udid}] 🔓 Play lock released — {reason}.")
            play_lock.release()

    tap_back_delay            = get_delay_env("TAP_BACK_DELAY", 3.0)
    before_thumb_check_delay  = get_delay_env("BEFORE_THUMBNAIL_CHECK_DELAY", 3.0)
    before_play_click_delay   = get_delay_env("BEFORE_PLAY_CLICK_DELAY", 3.0)
    play_lock_release_delay   = get_delay_env("PLAY_LOCK_RELEASE_DELAY", 3.0)


    # ── Point Check ───────────────────────────────────────────────────

    def point_check(old_point_value):
        nonlocal point_not_updated_count, point_error_start_time

        try:
            point_element = wait.until(EC.presence_of_element_located(
                (AppiumBy.ID, "com.view.ytrabbit:id/textView_points")
            ))
            point_value = point_element.text

            if point_value != old_point_value:
                live_status.update_status(udid, "idle", "points updated", points=point_value)
                logger.green(f"[{udid}] Points updated: {point_value}")
                return point_value

            else:
                point_not_updated_count += 1

                if point_error_start_time is None:
                    point_error_start_time = time.time()

                elapsed_time = int(time.time() - point_error_start_time)

                logger.red(f"[{udid}] Points not updated. "
                           f"(count: {point_not_updated_count}/{max_point_errors} | "
                           f"time: {elapsed_time}s/{max_point_error_time}s)")

                if point_not_updated_count >= max_point_errors and elapsed_time <= max_point_error_time:
                    logger.red(f"[{udid}] ⚠ {point_not_updated_count} point errors in "
                               f"{elapsed_time}s → restarting app...")
                    point_not_updated_count = 0
                    point_error_start_time  = None
                    restart_app()

                elif elapsed_time > max_point_error_time:
                    logger.log(f"[{udid}] → Time window expired. Resetting point error counter.")
                    point_not_updated_count = 0
                    point_error_start_time  = None

                return None

        except Exception as e:
            logger.red(f"[{udid}] ⚠ point_check failed: {e}")
            return None


    # ── Restart App ───────────────────────────────────────────────────

    def restart_app():
        pkg = os.getenv("APP_PACKAGE")
        live_status.update_status(udid, "restarting", "restarting app")
        logger.log(f"[{udid}] ⚠ Bug detected! Restarting app...")

        # ── if Appium itself is down, revive it before attempting any commands ──
        appium_port = int(os.getenv("APPIUM_PORT", "4723"))
        appium_timeout = int(os.getenv("APPIUM_START_TIMEOUT", "30"))

        try:
            driver.terminate_app(pkg)
        except Exception as e:
            logger.log(f"[{udid}] ⚠ terminate_app failed: {e}")
            if appium_manager.is_appium_connection_error(e):
                logger.log(f"[{udid}] ⚠ Appium connection lost — attempting to revive Appium...")
                if not appium_manager.ensure_appium_running(port=appium_port, max_wait=appium_timeout):
                    logger.log(f"[{udid}] ✗ Appium could not be restarted. Stopping thread.")
                    return False
                logger.log(f"[{udid}] ✓ Appium revived. Retrying terminate_app...")
                try:
                    driver.terminate_app(pkg)
                except Exception:
                    pass  # best-effort; continue to activate

        time.sleep(3)

        try:
            driver.activate_app(pkg)
        except Exception as e:
            logger.log(f"[{udid}] ⚠ activate_app failed: {e}")
            if appium_manager.is_appium_connection_error(e):
                logger.log(f"[{udid}] ⚠ Appium connection lost during activate — attempting to revive Appium...")
                if not appium_manager.ensure_appium_running(port=appium_port, max_wait=appium_timeout):
                    logger.log(f"[{udid}] ✗ Appium could not be restarted. Stopping thread.")
                    return False
                logger.log(f"[{udid}] ✓ Appium revived. Retrying activate_app...")
                try:
                    driver.activate_app(pkg)
                except Exception as retry_e:
                    logger.log(f"[{udid}] ✗ activate_app failed after Appium revival: {retry_e}")
                    return False
            else:
                return False

        time.sleep(5)

        # ── use a longer timeout for the post-restart click ──
        # 10+ emulators means the machine is under load — 45s gives enough headroom
        restart_wait = WebDriverWait(driver, 45)

        for attempt in range(5):
            try:
                element = restart_wait.until(EC.element_to_be_clickable(
                    (AppiumBy.ID, "com.view.ytrabbit:id/textView4df")
                ))
                element.click()
                logger.log(f"[{udid}] ✓ App restarted successfully (attempt {attempt + 1}).")
                frida_manager.reattach_if_enabled(udid, pkg)
                return True
            except Exception as e:
                logger.log(f"[{udid}] ⚠ Element click after restart attempt {attempt + 1}/5 failed: {e}")
                time.sleep(5)

        logger.log(f"[{udid}] ✗ Failed to click element after restart — all 5 attempts exhausted.")
        return False


    # ── Validate Duration ─────────────────────────────────────────────

    def is_valid_duration(value):
        try:
            duration = int(value.strip())

            if not watch_time_raw:
                return duration > 0

            if watch_time_raw.startswith("<="):
                threshold = int(watch_time_raw[2:].strip())
                return duration <= threshold

            elif watch_time_raw.startswith(">="):
                threshold = int(watch_time_raw[2:].strip())
                return duration >= threshold

            elif watch_time_raw.startswith("<"):
                threshold = int(watch_time_raw[1:].strip())
                return duration < threshold

            elif watch_time_raw.startswith(">"):
                threshold = int(watch_time_raw[1:].strip())
                return duration > threshold

            else:
                targets = set(
                    int(v.strip()) for v in watch_time_raw.split(",") if v.strip().isdigit()
                )
                return duration in targets

        except ValueError:
            return False


    # ── Wait For Video ────────────────────────────────────────────────

    def wait_for_video(duration):
        nonlocal lock_held
        total_wait = duration + buffer_time
        elapsed    = 0

        if stop_event.is_set():
            release_play_lock("stopped")
            return "stopped"

        # ── wait briefly after clicking play, then release play lock ────
        if play_lock is not None and lock_held:
            if not wait_step_delay(play_lock_release_delay, "before releasing play lock"):
                release_play_lock("stopped")
                return "stopped"
            release_play_lock("video is playing")

        live_status.update_status(udid, "watching", f"0s/{total_wait}s")
        logger.log(f"[{udid}] ▶ Video started. Waiting {total_wait}s ({duration}s + {buffer_time}s buffer)...")

        while not stop_event.is_set() and elapsed < total_wait:
            time.sleep(check_interval)
            elapsed += check_interval
            live_status.update_status(udid, "watching", f"{elapsed}s/{total_wait}s")
            logger.log(f"[{udid}] ⏱ Waiting... ({elapsed}s/{total_wait}s)")

            try:
                driver.current_activity
            except Exception as e:
                logger.log(f"[{udid}] ⚠ Session lost during video wait: {e}")
                return "session_lost"

        if stop_event.is_set():
            return "stopped"

        # ── acquire play lock BEFORE tapping back ────────────────────
        # Ensures tap back, point check, thumbnail check, and play click
        # are all serialized so only one emulator runs them at a time.
        if play_lock is not None and not lock_held:
            logger.log(f"[{udid}] 🔒 Video done — waiting for play lock before tap back...")
            play_lock.acquire()
            if stop_event.is_set():
                play_lock.release()
                return "stopped"
            lock_held = True
            logger.log(f"[{udid}] 🔒 Play lock acquired — ready to tap back.")

        logger.log(f"[{udid}] ✓ Video finished.")
        return "done"


    # ── Pause Gate ────────────────────────────────────────────────────
    # Called only at safe idle points (after point_check, after a skip).
    # Never interrupts a video in progress.

    def pause_gate():
        """Block here if a campaign setup is waiting. Safe to call only
        between videos — never while a video is counting down.
        Sets paused_ack so the campaign thread knows the driver is free."""
        if pause_event and pause_event.is_set():
            live_status.update_status(udid, "paused", "campaign / menu pause")
            logger.log(f"[{udid}] ⏸ Paused for campaign setup — waiting for it to finish...")
            if paused_ack:
                paused_ack.set()    # tell campaign side: driver is idle now
            while pause_event.is_set() and not stop_event.is_set():
                time.sleep(1)
            if paused_ack:
                paused_ack.clear()  # reset for next use
            if not stop_event.is_set():
                live_status.update_status(udid, "idle", "resumed")
                logger.log(f"[{udid}] ▶ Resumed main script after campaign setup.")


    # ── Main Loop ─────────────────────────────────────────────────────

    while not stop_event.is_set():
        try:
            time_element = wait.until(EC.presence_of_element_located(
                (AppiumBy.ID, "com.view.ytrabbit:id/textView_time")
            ))
            time_value = time_element.text.strip()

            if is_valid_duration(time_value):
                point_element = wait.until(EC.presence_of_element_located(
                    (AppiumBy.ID, "com.view.ytrabbit:id/textView_points")
                ))
                old_point_value = point_element.text

                duration = int(time_value)
                consecutive_skips = 0

                # ── locate play button (needed for click_fn lambda) ───
                image_element = wait.until(EC.element_to_be_clickable(
                    (AppiumBy.ID, "com.view.ytrabbit:id/imageView_img2")
                ))
                time.sleep(1)

                # ── acquire play lock before thumbnail check + play click ──
                if play_lock is not None and not lock_held:
                    logger.log(f"[{udid}] 🔒 Waiting for play lock...")
                    play_lock.acquire()
                    lock_held = True
                    logger.log(f"[{udid}] 🔒 Play lock acquired.")

                if not wait_step_delay(before_thumb_check_delay, "before thumbnail check"):
                    release_play_lock("stopped")
                    break

                def click_play():
                    if not wait_step_delay(before_play_click_delay, "before play click"):
                        return
                    image_element.click()

                # ── check thumbnail and click (or skip) ──────────────
                yt_result = yt_links_get.check_and_play(
                    driver      = driver,
                    udid        = udid,
                    skip_hashes = skip_hashes,
                    click_fn    = click_play
                )

                if stop_event.is_set():
                    release_play_lock("stopped")
                    break

                if yt_result == "skip":
                    # thumbnail matched skip list — use app's skip button
                    live_status.update_status(udid, "skipping", "matched skip thumbnail")
                    logger.log(f"[{udid}] ⏭ Video skipped. Loading next...")
                    skip_button = wait.until(EC.element_to_be_clickable(
                        (AppiumBy.ID, "com.view.ytrabbit:id/textView_chage")
                    ))
                    skip_button.click()
                    time.sleep(2)
                    # ── safe idle point: between videos ──
                    pause_gate()
                    continue
                # ─────────────────────────────────────────────────────
                # yt_result == "play" or "unknown" → wait for video end

                result = wait_for_video(duration)

                if result == "done":
                    driver.tap([(13, 943)], 100)
                    logger.log(f"[{udid}] ✓ Tapped back.")
                    if not wait_step_delay(tap_back_delay, "after tap back"):
                        break
                    point_check(old_point_value)
                    consecutive_errors = 0
                    # ── safe idle point: video done, points recorded ──
                    pause_gate()

                elif result == "stopped":
                    break

                elif result == "session_lost":
                    logger.log(f"[{udid}] ⚠ Session lost. Stopping thread.")
                    break

            else:
                consecutive_skips += 1
                live_status.update_status(udid, "skipping", f"invalid duration '{time_value}' ({consecutive_skips}/{max_skips})")
                logger.log(f"[{udid}] Skipping ({consecutive_skips}/{max_skips}). Value: '{time_value}'")

                if consecutive_skips >= max_skips:
                    consecutive_skips = 0
                    success = restart_app()
                    if not success:
                        logger.log(f"[{udid}] ⚠ Restart failed. Retrying in 10s...")
                        time.sleep(10)
                    continue

                skip_button = wait.until(EC.element_to_be_clickable(
                    (AppiumBy.ID, "com.view.ytrabbit:id/textView_chage")
                ))
                skip_button.click()
                time.sleep(2)
                # ── safe idle point: duration skipped, between videos ──
                pause_gate()

        except Exception as e:
            # ── safety: release lock if it was held when exception occurred ──
            release_play_lock("exception path")
            consecutive_errors += 1
            live_status.update_status(udid, "error", f"retry {consecutive_errors}/{max_errors}: {str(e)[:45]}")
            logger.log(f"[{udid}] Error ({consecutive_errors}/{max_errors}): {e}, retrying in 5s...")

            # ── if Appium is down, revive it immediately before the retry delay ──
            if appium_manager.is_appium_connection_error(e):
                appium_port = int(os.getenv("APPIUM_PORT", "4723"))
                appium_timeout = int(os.getenv("APPIUM_START_TIMEOUT", "30"))
                logger.log(f"[{udid}] ⚠ Appium connection error detected — attempting to revive Appium...")
                if not appium_manager.ensure_appium_running(port=appium_port, max_wait=appium_timeout):
                    logger.log(f"[{udid}] ✗ Appium could not be restarted. Stopping thread.")
                    break
                logger.log(f"[{udid}] ✓ Appium revived. Resetting error counter and retrying...")
                consecutive_errors = 0
                continue

            time.sleep(5)

            if consecutive_errors >= max_errors:
                logger.log(f"[{udid}] ⚠ Too many errors. Restarting app...")
                consecutive_errors = 0
                success = restart_app()
                if not success:
                    logger.log(f"[{udid}] ⚠ Restart failed. Stopping thread.")
                    break
            continue

    release_play_lock("exit cleanup")
    logger.log(f"[{udid}] Stop signal received. Exiting cleanly.")
