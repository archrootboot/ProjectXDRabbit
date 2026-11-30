/**
 * Frida Hook Script — X_DRabbit (com.view.ytrabbit)
 * Target: Bypass YouTube playback detection
 *
 * Research Purpose: Cybersecurity University Research
 *
 * Root cause analysis:
 *   SFloatingWindow service starts when user clicks Watch.
 *   It polls isYoutubePlaying() via a Handler/Runnable every few seconds.
 *   If YouTube is never detected within 35s (PLAYBACK_START_TIMEOUT_MS),
 *   it calls safeStopFloatingWindow(END_NOT_PLAYED=-3, false, true).
 *   ViewActivity reads YTrabbitApp.c == -3 → shows "No playback detected".
 *   ViewActivity reads YTrabbitApp.c == -2 → calls addlog API → awards points.
 *
 * Fix strategy (layered):
 *   Hook 1: isYoutubePlaying()      → always return true
 *   Hook 2: isVideoEnded()          → always return false
 *   Hook 3: safeStopFloatingWindow  → force resultCode to END_COMPLETED (-2)
 *   Hook 4: YTrabbitApp.c setter    → intercept result code write, force -2
 *   Hook 5: SharedPrefs monitor     → capture token for research
 */

console.log("[*] YTRabbit Frida Hook Loading...");

function installHooks() {
    Java.perform(function () {

        var SFW = Java.use("com.view.ytrabbit.activity.SFloatingWindow");
        var END_COMPLETED = -2;
        var END_NOT_PLAYED = -3;

        // =========================================================
        // HOOK 1: isYoutubePlaying() — PRIMARY TARGET
        // Forces the app to always believe YouTube is playing
        // =========================================================
        SFW.isYoutubePlaying.implementation = function () {
            send("[+] HOOK HIT: isYoutubePlaying() → forcing TRUE");
            return true;
        };
        console.log("[*] Hook 1 set: isYoutubePlaying() → always true");


        // =========================================================
        // HOOK 2: isVideoEnded() — ANTI-CHEAT BYPASS
        // Forces video to never "end" prematurely
        // =========================================================
        SFW.isVideoEnded.implementation = function () {
            send("[+] HOOK HIT: isVideoEnded() → forcing FALSE");
            return false;
        };
        console.log("[*] Hook 2 set: isVideoEnded() → always false");


        // =========================================================
        // HOOK 3: safeStopFloatingWindow(int, boolean, boolean)
        // This is the DEFINITIVE bypass — intercepts the final result
        // before it reaches ViewActivity.
        // END_NOT_PLAYED = -3  → we replace with END_COMPLETED = -2
        // =========================================================
        SFW.safeStopFloatingWindow.implementation = function (resultCode, p2, p3) {
            send("[+] HOOK HIT: safeStopFloatingWindow(resultCode=" + resultCode + ", " + p2 + ", " + p3 + ")");

            if (resultCode === END_NOT_PLAYED) {
                send("[!] Intercepted END_NOT_PLAYED (-3) → replacing with END_COMPLETED (-2)");
                resultCode = END_COMPLETED;
            }

            // Call original with forced resultCode = END_COMPLETED
            return this.safeStopFloatingWindow(resultCode, p2, p3);
        };
        console.log("[*] Hook 3 set: safeStopFloatingWindow → force END_COMPLETED");


        // =========================================================
        // HOOK 4: YTrabbitApp.c field — backup via field polling
        // Simple approach: enumerate instance and directly fix the field
        // =========================================================
        try {
            Java.choose("com.view.ytrabbit.YTrabbitApp", {
                onMatch: function(instance) {
                    send("[🔍] YTrabbitApp.c=" + instance.c.value + " m=" + instance.m.value);
                    // Direct patch: if already set to -3, fix immediately
                    if (instance.c.value === END_NOT_PLAYED) {
                        instance.c.value = END_COMPLETED;
                        send("[!] Patched YTrabbitApp.c: -3 → -2");
                    }
                },
                onComplete: function() {}
            });
            console.log("[*] Hook 4 set: YTrabbitApp.c instant check");
        } catch(e) {
            console.log("[!] Hook 4 warn (non-critical): " + e);
        }


        // =========================================================
        // HOOK 5: Monitor SharedPreferences — capture token & UUID
        // =========================================================
        try {
            var SharedPreferencesImpl = Java.use("android.app.SharedPreferencesImpl");
            SharedPreferencesImpl.getString.overload(
                "java.lang.String", "java.lang.String"
            ).implementation = function (key, defVal) {
                var result = this.getString.call(this, key, defVal);
                var watchKeys = ["Token_", "UUID_", "Email_", "Name_"];
                if (watchKeys.indexOf(key) !== -1) {
                    send("[🔑] SharedPrefs READ: " + key + " = " + result);
                }
                return result;
            };
            console.log("[*] Hook 5 set: SharedPreferences token monitor");
        } catch(e) {
            console.log("[!] Hook 5 warn: " + e);
        }


        // =========================================================
        // HOOK 6: Monitor findYoutubeController (diagnostic)
        // =========================================================
        SFW.findYoutubeController.implementation = function () {
            var result = this.findYoutubeController.call(this);
            send("[~] findYoutubeController() = " + (result === null ? "NULL (not detected)" : "found"));
            return result;
        };
        console.log("[*] Hook 6 set: findYoutubeController monitor");


        console.log("\n[\u2705] All hooks installed!");
        console.log("[*] Hooks will intercept playback detection and force point award.");
        console.log("[*] Watch the log file for HOOK HIT messages.\n");

    });  // end Java.perform
}

installHooks();
