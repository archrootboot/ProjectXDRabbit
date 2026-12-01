/**
 * Frida Hook Script -- X_DRabbit (com.view.ytrabbit)
 * Target: Bypass YouTube playback detection
 *
 * Research Purpose: Cybersecurity University Research
 *
 * NOTE: Keep all log output strictly ASCII so Windows cp1252 / redirected
 * stdout can never throw UnicodeEncodeError in frida-tools.
 */

console.log("[*] YTRabbit Frida Hook Loading...");

function installHooks() {
    Java.perform(function () {

        var SFW = Java.use("com.view.ytrabbit.activity.SFloatingWindow");
        var END_COMPLETED = -2;
        var END_NOT_PLAYED = -3;
        var playTickCount = 0;

        // =========================================================
        // HOOK 0: Bypass Notification Listener permission checks
        // shouldTick() and ViewActivity check this BEFORE isYoutubePlaying()
        // =========================================================
        try {
            SFW.isNotificationListenerEnabled.implementation = function () {
                return true;
            };
            console.log("[*] Hook 0a set: SFloatingWindow.isNotificationListenerEnabled() -> true");
        } catch (e) {
            console.log("[!] Hook 0a warn: " + e);
        }

        try {
            var NotifCompat = Java.use("C.z");
            var pkgName = "com.view.ytrabbit";
            NotifCompat.a.overload("android.content.Context").implementation = function (ctx) {
                var result = this.a(ctx);
                try {
                    if (result !== null && !result.contains(pkgName)) {
                        result.add(pkgName);
                    }
                } catch (inner) {}
                return result;
            };
            console.log("[*] Hook 0b set: NotificationManagerCompat (C.z.a) -> always includes com.view.ytrabbit");
        } catch (e) {
            console.log("[!] Hook 0b warn: " + e);
        }


        // =========================================================
        // HOOK 1: isYoutubePlaying() -- PRIMARY TARGET
        // Forces the app to always believe YouTube is playing
        // =========================================================
        SFW.isYoutubePlaying.implementation = function () {
            playTickCount++;
            if (playTickCount === 1 || playTickCount % 10 === 0) {
                console.log("[+] HOOK HIT: isYoutubePlaying() -> TRUE (tick #" + playTickCount + ")");
            }
            return true;
        };
        console.log("[*] Hook 1 set: isYoutubePlaying() -> always true");


        // =========================================================
        // HOOK 2: isVideoEnded() -- ANTI-CHEAT BYPASS
        // Forces video to never "end" prematurely
        // =========================================================
        SFW.isVideoEnded.implementation = function () {
            return false;
        };
        console.log("[*] Hook 2 set: isVideoEnded() -> always false");


        // =========================================================
        // HOOK 3: safeStopFloatingWindow(int, boolean, boolean)
        // Intercepts the final result before it reaches ViewActivity.
        // END_NOT_PLAYED = -3 -> replace with END_COMPLETED = -2
        // =========================================================
        SFW.safeStopFloatingWindow.implementation = function (resultCode, p2, p3) {
            console.log("[+] HOOK HIT: safeStopFloatingWindow(resultCode=" + resultCode + ", " + p2 + ", " + p3 + ")");

            if (resultCode === END_NOT_PLAYED) {
                console.log("[!] Intercepted END_NOT_PLAYED (-3) -> replacing with END_COMPLETED (-2)");
                resultCode = END_COMPLETED;
            }

            playTickCount = 0;
            return this.safeStopFloatingWindow(resultCode, p2, p3);
        };
        console.log("[*] Hook 3 set: safeStopFloatingWindow -> force END_COMPLETED (-2)");


        // =========================================================
        // HOOK 3b: Lifecycle logs for SFloatingWindow
        // =========================================================
        try {
            SFW.onCreate.implementation = function () {
                playTickCount = 0;
                console.log("[+] SFloatingWindow.onCreate() started");
                return this.onCreate();
            };
            SFW.showCompleteState.implementation = function () {
                console.log("[+] SFloatingWindow.showCompleteState() reached (countdown complete)");
                return this.showCompleteState();
            };
            console.log("[*] Hook 3b set: SFloatingWindow lifecycle logs");
        } catch (e) {
            console.log("[!] Hook 3b warn: " + e);
        }


        // =========================================================
        // HOOK 4: YTrabbitApp.c instant check (ASCII only)
        // =========================================================
        try {
            Java.choose("com.view.ytrabbit.YTrabbitApp", {
                onMatch: function (instance) {
                    console.log("[CHECK] YTrabbitApp.c=" + instance.c.value + " m=" + instance.m.value);
                    if (instance.c.value === END_NOT_PLAYED) {
                        instance.c.value = END_COMPLETED;
                        console.log("[!] Patched YTrabbitApp.c: -3 -> -2");
                    }
                },
                onComplete: function () {}
            });
            console.log("[*] Hook 4 set: YTrabbitApp.c instant check");
        } catch (e) {
            console.log("[!] Hook 4 warn (non-critical): " + e);
        }


        // =========================================================
        // HOOK 5: Monitor SharedPreferences -- capture token & UUID
        // =========================================================
        try {
            var SharedPreferencesImpl = Java.use("android.app.SharedPreferencesImpl");
            SharedPreferencesImpl.getString.overload(
                "java.lang.String", "java.lang.String"
            ).implementation = function (key, defVal) {
                var result = this.getString.call(this, key, defVal);
                var watchKeys = ["Token_", "UUID_", "Email_", "Name_"];
                if (watchKeys.indexOf(key) !== -1) {
                    console.log("[KEY] SharedPrefs READ: " + key + " = " + result);
                }
                return result;
            };
            console.log("[*] Hook 5 set: SharedPreferences token monitor");
        } catch (e) {
            console.log("[!] Hook 5 warn: " + e);
        }


        // =========================================================
        // HOOK 6: Monitor findYoutubeController (diagnostic)
        // =========================================================
        try {
            SFW.findYoutubeController.implementation = function () {
                var result = this.findYoutubeController.call(this);
                return result;
            };
            console.log("[*] Hook 6 set: findYoutubeController monitor");
        } catch (e) {
            console.log("[!] Hook 6 warn: " + e);
        }


        console.log("\n[OK] All hooks installed!");
        console.log("[*] Hooks will intercept playback detection and force point award.");
        console.log("[*] Watch this log for HOOK HIT messages.\n");
    });
}

installHooks();
