/**
 * Frida Hook Script — X_DRabbit (com.view.ytrabbit)
 * Target: Bypass YouTube playback detection
 * 
 * Research Purpose: Cybersecurity University Research
 * 
 * What this does:
 *   Hooks SFloatingWindow.isYoutubePlaying() and forces it to always
 *   return TRUE — making the app believe YouTube is playing even when it
 *   isn't, so points are awarded unconditionally.
 *
 * Usage:
 *   frida -U -n com.view.ytrabbit -l frida_hook_ytrabbit.js
 *   OR (spawn mode):
 *   frida -U -f com.view.ytrabbit -l frida_hook_ytrabbit.js --no-pause
 */

console.log("[*] YTRabbit Frida Hook Loading...");
console.log("[*] Target: com.view.ytrabbit.activity.SFloatingWindow");

// Wait for Java/ART VM to be available before hooking
function installHooks() {
    Java.perform(function () {
    // =========================================================
    // HOOK 1: isYoutubePlaying() — PRIMARY TARGET
    // This method returns boolean (Z) — true means YouTube is playing
    // We force it to ALWAYS return true
    // =========================================================
    var SFloatingWindow = Java.use("com.view.ytrabbit.activity.SFloatingWindow");

    SFloatingWindow.isYoutubePlaying.implementation = function () {
        console.log("[+] HOOK HIT: isYoutubePlaying() called → forcing return TRUE");
        return true;  // <-- bypass: always claim YouTube is playing
    };

    console.log("[*] Hook 1 set: isYoutubePlaying() → always true");


    // =========================================================
    // HOOK 2: findYoutubeController() — SECONDARY TARGET
    // Returns a MediaController — if null, isYoutubePlaying returns false
    // We can optionally monitor this but Hook 1 already bypasses it
    // =========================================================
    SFloatingWindow.findYoutubeController.implementation = function () {
        console.log("[~] findYoutubeController() called (intercepted but letting it run)");
        var result = this.findYoutubeController.call(this);
        if (result === null) {
            console.log("[!] findYoutubeController returned NULL (YouTube not detected natively)");
            console.log("[+] But isYoutubePlaying hook will override — no issue.");
        } else {
            console.log("[+] findYoutubeController found a MediaController");
        }
        return result;
    };

    console.log("[*] Hook 2 set: findYoutubeController() monitoring");


    // =========================================================
    // HOOK 3: isVideoEnded() — ANTI-CHEAT BYPASS
    // If this returns true, the floating window stops and no points
    // We force it to ALWAYS return false (video never "ends" prematurely)
    // =========================================================
    SFloatingWindow.isVideoEnded.implementation = function () {
        console.log("[+] HOOK HIT: isVideoEnded() called → forcing return FALSE");
        return false;  // video is "never ended"
    };

    console.log("[*] Hook 3 set: isVideoEnded() → always false");


    // =========================================================
    // HOOK 4: Monitor the /log/addlog API call
    // Intercept OkHttp to see what gets sent when points are awarded
    // =========================================================
    try {
        var OkHttpClient = Java.use("okhttp3.OkHttpClient");
        var Request = Java.use("okhttp3.Request");

        // Hook OkHttp's newCall to intercept outgoing requests
        OkHttpClient.newCall.implementation = function (request) {
            var url = request.url().toString();
            if (url.indexOf("yt-rabbit.com") !== -1) {
                console.log("\n[📡] API CALL DETECTED:");
                console.log("     URL: " + url);
                // Try to read request body
                var body = request.body();
                if (body !== null) {
                    var buffer = Java.use("okio.Buffer").$new();
                    body.writeTo(buffer);
                    console.log("     BODY: " + buffer.readUtf8());
                }
            }
            return this.newCall.call(this, request);
        };
        console.log("[*] Hook 4 set: OkHttp API call monitor for yt-rabbit.com");
    } catch (e) {
        console.log("[!] Hook 4 failed (OkHttp version mismatch): " + e);
    }


    // =========================================================
    // HOOK 5: Monitor SharedPreferences — watch token & points
    // =========================================================
    try {
        var SharedPreferencesImpl = Java.use("android.app.SharedPreferencesImpl");

        SharedPreferencesImpl.getString.overload(
            "java.lang.String", "java.lang.String"
        ).implementation = function (key, defVal) {
            var result = this.getString.call(this, key, defVal);
            var watchKeys = ["Token_", "UUID_", "Email_", "Name_"];
            if (watchKeys.indexOf(key) !== -1) {
                console.log("[🔑] SharedPrefs READ: " + key + " = " + result);
            }
            return result;
        };
        console.log("[*] Hook 5 set: SharedPreferences token monitor");
    } catch (e) {
        console.log("[!] Hook 5 failed: " + e);
    }

    console.log("\n[✅] All hooks installed successfully!");
    console.log("[*] Now open the app, navigate to ViewActivity, start watching a video.");
    console.log("[*] The playback detection will be bypassed — points will be awarded.");
    console.log("[*] Watch the console for API calls to /log/addlog\n");
    });  // end Java.perform
}  // end installHooks

// Try immediately — if Java is not ready yet, retry via VM init event
if (Java.available) {
    installHooks();
} else {
    Java.androidVersion;  // touch Java object to trigger deferred init
    setTimeout(installHooks, 500);
}
