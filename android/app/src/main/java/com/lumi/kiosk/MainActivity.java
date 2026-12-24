package com.lumi.kiosk;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.role.RoleManager;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.net.http.SslCertificate;
import android.net.http.SslError;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.provider.Settings;
import android.text.InputType;
import android.util.Log;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.PermissionRequest;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.SslErrorHandler;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebStorage;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.net.URLEncoder;
import java.security.MessageDigest;
import java.security.cert.X509Certificate;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import javax.crypto.SecretKeyFactory;
import javax.crypto.spec.PBEKeySpec;

/**
 * The kiosk: the Lumi display full screen in a web view, plus a worker thread that finds
 * the server, enrolls this tablet and long-polls it for the state set in Admin → Kiosks.
 *
 * Hidden escape hatch: tap the top-left corner 7 times, then enter the kiosk PIN (works
 * offline) or the admin password.
 */
public class MainActivity extends Activity {
    private static final String TAG = "LumiKiosk";
    private static final int REQ_MIC = 7;
    private static final int REQ_HOME = 8;
    private static final int POLL_WAIT_S = 25;

    private Prefs prefs;
    private Trust trust;
    private Http http;
    private Discovery discovery;

    private WebView web;
    private LinearLayout overlay;
    private TextView title;
    private TextView detail;
    private ProgressBar spinner;
    private View dim;
    private LinearLayout buttons;

    private final Handler ui = new Handler(Looper.getMainLooper());
    private AudioRoute audioRoute;
    private final ExecutorService bg = Executors.newCachedThreadPool();

    private volatile int workerGen;
    private volatile String lastError;
    private boolean resumed;
    private boolean displayLoaded;
    private String loadedServer;
    private int lockPromptedRev = Integer.MIN_VALUE;
    private int cornerTaps;
    private long cornerFirstTap;
    private PermissionRequest pendingMic;
    private java.util.List<String> pendingResources = new java.util.ArrayList<>();
    private boolean askedHome;

    // ------------------------------------------------------------------ lifecycle
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = new Prefs(this);
        trust = new Trust(prefs);
        http = new Http(trust);
        discovery = new Discovery(this, prefs, trust, http);

        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        if (Build.VERSION.SDK_INT >= 27) {
            setShowWhenLocked(true);
            setTurnScreenOn(true);
        } else {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON);
        }
        setContentView(buildUi());
        hideSystemUi();
        applyBrightness();

        KioskLock.prepare(this);
        if (!KioskLock.isDeviceOwner(this) && checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_MIC);
        }

        // Known server and device: show the display at once, the worker confirms it.
        String server = prefs.serverUrl();
        if (server != null && prefs.displayDevice() != null && prefs.kioskToken() != null) loadDisplay(server, null);
        else status(getString(R.string.searching), "", true, false);
        startWorker();
        audioRoute = new AudioRoute(this, ui);
        audioRoute.start();
    }

    @Override
    protected void onResume() {
        super.onResume();
        resumed = true;
        hideSystemUi();
        applyLock(prefs.rev());
    }

    @Override
    protected void onPause() {
        resumed = false;
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        workerGen++; // the worker notices and exits
        if (audioRoute != null) audioRoute.stop();
        bg.shutdownNow();
        if (web != null) web.destroy();
        super.onDestroy();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) hideSystemUi();
    }

    @SuppressWarnings("deprecation")
    @Override
    public void onBackPressed() {
        // The display has no back navigation; never leave the kiosk.
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        if (requestCode == REQ_MIC && pendingMic != null) {
            // Grant what the page asked for and Android now allows (the microphone and/or the camera).
            java.util.List<String> ok = new java.util.ArrayList<>();
            for (String r : pendingResources) if (checkSelfPermission(androidPermission(r)) == PackageManager.PERMISSION_GRANTED) ok.add(r);
            if (ok.isEmpty()) pendingMic.deny();
            else pendingMic.grant(ok.toArray(new String[0]));
            pendingMic = null;
        }
    }

    @Override
    public boolean dispatchTouchEvent(MotionEvent ev) {
        if (ev.getActionMasked() == MotionEvent.ACTION_DOWN && ev.getX() < dp(80) && ev.getY() < dp(80)) {
            long now = SystemClock.uptimeMillis();
            if (now - cornerFirstTap > 4000) {
                cornerFirstTap = now;
                cornerTaps = 0;
            }
            if (++cornerTaps >= 7) {
                cornerTaps = 0;
                cornerFirstTap = 0;
                onCornerGesture();
            }
        }
        return super.dispatchTouchEvent(ev);
    }

    // ------------------------------------------------------------------ UI
    private int dp(int v) {
        return (int) TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, getResources().getDisplayMetrics());
    }

    @SuppressWarnings("deprecation")
    private void hideSystemUi() {
        getWindow().getDecorView().setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_LAYOUT_STABLE | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
    }

    private View buildUi() {
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);

        web = new WebView(this);
        web.setBackgroundColor(Color.BLACK);
        configureWebView(web);
        root.addView(web, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        overlay = new LinearLayout(this);
        overlay.setOrientation(LinearLayout.VERTICAL);
        overlay.setGravity(Gravity.CENTER);
        overlay.setPadding(dp(32), dp(32), dp(32), dp(32));
        GradientDrawable bgd = new GradientDrawable(GradientDrawable.Orientation.TL_BR, new int[]{0xff23233a, 0xff0d0d17, 0xff030305});
        overlay.setBackground(bgd);
        overlay.setClickable(true);

        ImageView icon = new ImageView(this);
        icon.setImageResource(R.mipmap.ic_launcher);
        overlay.addView(icon, new LinearLayout.LayoutParams(dp(88), dp(88)));

        title = new TextView(this);
        title.setTextColor(Color.WHITE);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 26);
        title.setGravity(Gravity.CENTER);
        title.setPadding(0, dp(24), 0, dp(8));
        overlay.addView(title);

        detail = new TextView(this);
        detail.setTextColor(0xb3ffffff);
        detail.setTextSize(TypedValue.COMPLEX_UNIT_SP, 17);
        detail.setGravity(Gravity.CENTER);
        detail.setMaxWidth(dp(560));
        overlay.addView(detail);

        spinner = new ProgressBar(this);
        LinearLayout.LayoutParams sp = new LinearLayout.LayoutParams(dp(40), dp(40));
        sp.topMargin = dp(28);
        overlay.addView(spinner, sp);

        buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        buttons.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams bp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        bp.topMargin = dp(28);
        buttons.addView(button(R.string.retry, v -> searchAgain()));
        buttons.addView(button(R.string.manual, v -> askServerAddress()));
        buttons.addView(button(R.string.wifi, v -> openSettings(Settings.ACTION_WIFI_SETTINGS)));
        overlay.addView(buttons, bp);

        root.addView(overlay, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        // Extra dimming below what the backlight can do (cheap panels stay bright at their minimum).
        dim = new View(this);
        dim.setBackgroundColor(Color.BLACK);
        dim.setAlpha(0f);
        dim.setClickable(false);
        dim.setFocusable(false);
        dim.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        root.addView(dim, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        return root;
    }

    private Button button(int label, View.OnClickListener click) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
        b.setOnClickListener(click);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(dp(6), 0, dp(6), 0);
        b.setLayoutParams(lp);
        return b;
    }

    /** Shows the native status screen over the web view. Buttons only while unlocked. */
    private void status(String t, String d, boolean spin, boolean withButtons) {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            ui.post(() -> status(t, d, spin, withButtons));
            return;
        }
        if (isDestroyed()) return;
        title.setText(t);
        detail.setText(d);
        spinner.setVisibility(spin ? View.VISIBLE : View.GONE);
        boolean unlocked = !KioskLock.isLocked(this) && !prefs.lockDesired();
        buttons.setVisibility(withButtons && unlocked ? View.VISIBLE : View.GONE);
        overlay.setVisibility(View.VISIBLE);
    }

    private void openSettings(String action) {
        try {
            startActivity(new Intent(action).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        } catch (RuntimeException e) {
            Log.w(TAG, "settings", e);
        }
    }

    // ------------------------------------------------------------------ web view
    private void configureWebView(WebView w) {
        WebSettings s = w.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false); // radio/YouTube start from voice commands
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setSupportMultipleWindows(false);
        s.setUserAgentString(s.getUserAgentString() + " LumiKiosk/" + BuildConfig.VERSION_NAME);
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG);
        w.setOverScrollMode(View.OVER_SCROLL_NEVER);

        w.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                if (!request.isForMainFrame()) return false;
                return !sameOrigin(request.getUrl(), prefs.serverUrl()); // never navigate away from the display
            }

            @Override
            public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
                String server = prefs.serverUrl();
                Uri u = Uri.parse(error.getUrl());
                if (server == null || u.getHost() == null || !u.getHost().equals(Uri.parse(server).getHost())) {
                    handler.cancel();
                    return;
                }
                int port = u.getPort() > 0 ? u.getPort() : 443;
                byte[] der = certDer(error.getCertificate());
                bg.execute(() -> {
                    boolean ok = trust.verifyLeaf(u.getHost(), port, der);
                    ui.post(() -> {
                        if (ok) handler.proceed();
                        else {
                            handler.cancel();
                            lastError = getString(R.string.cert_changed);
                        }
                    });
                });
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (!request.isForMainFrame() || !displayLoaded) return;
                status(getString(R.string.offline), "", true, false);
                ui.postDelayed(() -> {
                    if (displayLoaded && !isDestroyed()) {
                        overlay.setVisibility(View.GONE);
                        web.reload();
                    }
                }, 5000);
            }

            @Override
            public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
                ui.post(MainActivity.this::recreate);
                return true;
            }
        });

        w.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onPermissionRequest(PermissionRequest request) {
                // Only the Lumi server, and only the microphone (voice) and the camera (hand gestures).
                if (!sameOrigin(request.getOrigin(), prefs.serverUrl())) {
                    request.deny();
                    return;
                }
                java.util.List<String> wanted = new java.util.ArrayList<>();
                java.util.List<String> ask = new java.util.ArrayList<>();
                for (String r : request.getResources()) {
                    String perm = androidPermission(r);
                    if (perm == null) {
                        request.deny();
                        return;
                    }
                    wanted.add(r);
                    if (checkSelfPermission(perm) != PackageManager.PERMISSION_GRANTED) ask.add(perm);
                }
                if (ask.isEmpty()) {
                    request.grant(wanted.toArray(new String[0]));
                } else {
                    pendingMic = request;
                    pendingResources = wanted;
                    requestPermissions(ask.toArray(new String[0]), REQ_MIC);
                }
            }
        });
    }

    /** The Android permission behind a WebView capture request, or null for anything else. */
    private static String androidPermission(String resource) {
        if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(resource)) return Manifest.permission.RECORD_AUDIO;
        if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(resource)) return Manifest.permission.CAMERA;
        return null;
    }

    private static boolean sameOrigin(Uri u, String server) {
        if (u == null || server == null) return false;
        Uri s = Uri.parse(server);
        return eq(u.getScheme(), s.getScheme()) && eq(u.getHost(), s.getHost()) && port(u) == port(s);
    }

    private static int port(Uri u) {
        if (u.getPort() > 0) return u.getPort();
        return "https".equals(u.getScheme()) ? 443 : 80;
    }

    private static boolean eq(String a, String b) {
        return a != null && a.equalsIgnoreCase(b);
    }

    @SuppressWarnings("deprecation")
    private static byte[] certDer(SslCertificate c) {
        if (c == null) return null;
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                X509Certificate x = c.getX509Certificate();
                return x == null ? null : x.getEncoded();
            }
            Bundle b = SslCertificate.saveState(c);
            return b == null ? null : b.getByteArray("x509-certificate");
        } catch (Exception e) {
            return null;
        }
    }

    private void loadDisplay(String server, String token) {
        String url = server + "/?kiosk=1";
        if (token != null) {
            try {
                url += "&token=" + URLEncoder.encode(token, "UTF-8"); // the display stores it, then drops it from the URL
            } catch (java.io.UnsupportedEncodingException e) {
                throw new IllegalStateException(e);
            }
        }
        loadedServer = server;
        displayLoaded = true;
        overlay.setVisibility(View.GONE);
        web.loadUrl(url);
    }

    private void clearDisplay() {
        displayLoaded = false;
        loadedServer = null;
        web.loadUrl("about:blank");
        WebStorage.getInstance().deleteAllData();
        CookieManager.getInstance().removeAllCookies(null);
    }

    // ------------------------------------------------------------------ lock & brightness
    private void applyLock(int rev) {
        if (!resumed || isDestroyed()) return;
        boolean want = prefs.lockDesired();
        boolean locked = KioskLock.isLocked(this);
        if (want && !locked) {
            if (requestHomeApp()) return; // onResume locks once the dialog closes
            // Screen pinning asks the user: ask once per state change, not on every poll.
            if (KioskLock.isDeviceOwner(this) || lockPromptedRev != rev) {
                lockPromptedRev = rev;
                KioskLock.lock(this);
            }
        } else if (!want && locked) {
            KioskLock.unlock(this);
        }
    }

    /** Admin percentage → backlight. The window value is linear light, which the eye sees
     *  roughly as its square root: without the curve 50 % looks almost full and the whole
     *  dark half of the range is squeezed into the last few percent. Below 15 % a black
     *  layer dims further than the panel's minimum. */
    private void applyBrightness() {
        WindowManager.LayoutParams lp = getWindow().getAttributes();
        int b = prefs.brightness();
        if (b < 0) {
            lp.screenBrightness = WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE;
            dim.setAlpha(0f);
        } else {
            float p = Math.min(100, Math.max(1, b)) / 100f;
            lp.screenBrightness = Math.max(0.004f, (float) Math.pow(p, 2.2));
            dim.setAlpha(b < 15 ? (15 - b) / 14f * 0.55f : 0f);
        }
        getWindow().setAttributes(lp);
    }

    // ------------------------------------------------------------------ home app
    /** The default home app is what Android opens after a reboot and on the Home key. Without
     *  device owner that is the only way to come back to the kiosk after the tablet restarts. */
    private boolean isDefaultHome() {
        if (Build.VERSION.SDK_INT >= 29) {
            RoleManager rm = getSystemService(RoleManager.class);
            if (rm != null && rm.isRoleAvailable(RoleManager.ROLE_HOME)) return rm.isRoleHeld(RoleManager.ROLE_HOME);
        }
        ResolveInfo r = getPackageManager().resolveActivity(new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME), PackageManager.MATCH_DEFAULT_ONLY);
        return r != null && r.activityInfo != null && getPackageName().equals(r.activityInfo.packageName);
    }

    /** Asks once per start to become the home app. True when a system dialog was opened
     *  (locking waits for it: a pinned screen would hide the dialog). */
    private boolean requestHomeApp() {
        if (askedHome || KioskLock.isDeviceOwner(this) || isDefaultHome()) return false;
        askedHome = true;
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                RoleManager rm = getSystemService(RoleManager.class);
                if (rm != null && rm.isRoleAvailable(RoleManager.ROLE_HOME)) {
                    startActivityForResult(rm.createRequestRoleIntent(RoleManager.ROLE_HOME), REQ_HOME);
                    return true;
                }
            }
            startActivity(new Intent(Settings.ACTION_HOME_SETTINGS));
            return true;
        } catch (RuntimeException e) {
            Log.w(TAG, "home app request", e);
            return false;
        }
    }

    // ------------------------------------------------------------------ worker
    private void startWorker() {
        final int gen = ++workerGen;
        Thread t = new Thread(() -> workerLoop(gen), "lumi-kiosk-worker");
        t.setDaemon(true);
        t.start();
    }

    private boolean alive(int gen) {
        return gen == workerGen;
    }

    private void workerLoop(int gen) {
        int failures = 0;
        while (alive(gen)) {
            try {
                String server = prefs.serverUrl();
                if (server == null || failures >= 3) {
                    if (!displayLoaded) status(getString(R.string.searching), "", true, false);
                    String found = discovery.find(range -> {
                        if (!displayLoaded) status(getString(R.string.searching), getString(R.string.searching_detail, range), true, false);
                    });
                    if (!alive(gen)) return;
                    if (found == null) {
                        if (!displayLoaded) status(getString(R.string.not_found), getString(R.string.not_found_detail), false, true);
                        sleep(failures >= 3 ? 30000 : 15000);
                        continue;
                    }
                    discovery.pinIdentity(found);
                    prefs.setServerUrl(found);
                    server = found;
                    failures = 0;
                }
                if (prefs.kioskToken() == null) {
                    if (!displayLoaded) status(getString(R.string.connecting, Uri.parse(server).getHost()), "", true, false);
                    enroll(server);
                }
                JSONObject state = http.postJson(server + "/api/kiosk/poll?wait=" + POLL_WAIT_S, prefs.kioskToken(), report(), (POLL_WAIT_S + 20) * 1000);
                failures = 0;
                lastError = null;
                if (!alive(gen)) return;
                onUiAndWait(() -> apply(state, gen));
            } catch (Http.HttpError e) {
                if (e.code == 401) {
                    prefs.clearKiosk(); // removed in the admin panel: enroll again
                    continue;
                }
                failures++;
                lastError = e.getMessage();
                sleep(backoff(failures));
            } catch (InterruptedException e) {
                return;
            } catch (Exception e) {
                failures++;
                lastError = e.toString();
                Log.w(TAG, "worker", e);
                if (!displayLoaded) status(getString(R.string.offline), lastError, true, true);
                sleep(backoff(failures));
            }
        }
    }

    private static long backoff(int failures) {
        return Math.min(30000, 1000L << Math.min(failures, 5));
    }

    private static void sleep(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private void onUiAndWait(Runnable r) throws InterruptedException {
        CountDownLatch done = new CountDownLatch(1);
        ui.post(() -> {
            try {
                r.run();
            } finally {
                done.countDown();
            }
        });
        done.await(15, TimeUnit.SECONDS);
    }

    private void enroll(String server) throws Exception {
        String name = null;
        if (Build.VERSION.SDK_INT >= 25) name = Settings.Global.getString(getContentResolver(), Settings.Global.DEVICE_NAME);
        JSONObject body = new JSONObject()
                .put("install_id", prefs.installId())
                .put("name", name == null ? Build.MODEL : name)
                .put("model", Build.MANUFACTURER + " " + Build.MODEL)
                .put("android", Build.VERSION.RELEASE)
                .put("app_version", BuildConfig.VERSION_NAME);
        JSONObject r = http.postJson(server + "/api/kiosk/enroll", null, body, 15000);
        prefs.setKiosk(r.getString("kiosk_id"), r.getString("token"));
        prefs.setRev(0);
        prefs.setDisplayDevice(null);
    }

    private JSONObject report() throws Exception {
        JSONObject r = new JSONObject();
        r.put("rev", prefs.rev());
        r.put("device_id", prefs.displayDevice() == null ? JSONObject.NULL : prefs.displayDevice());
        r.put("locked", KioskLock.isLocked(this));
        r.put("lock_mode", KioskLock.mode(this));
        r.put("device_owner", KioskLock.isDeviceOwner(this));
        r.put("default_home", isDefaultHome());
        Intent battery = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (battery != null) {
            int level = battery.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
            int scale = battery.getIntExtra(BatteryManager.EXTRA_SCALE, 100);
            if (level >= 0 && scale > 0) r.put("battery", Math.round(level * 100f / scale));
            r.put("charging", battery.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0);
        }
        int[] ip = Discovery.localIpv4(this);
        if (ip != null) r.put("ip", Discovery.ipString(ip[0]));
        r.put("server_url", prefs.serverUrl());
        r.put("app_version", BuildConfig.VERSION_NAME);
        r.put("app_version_code", BuildConfig.VERSION_CODE);
        r.put("model", Build.MANUFACTURER + " " + Build.MODEL);
        r.put("android", Build.VERSION.RELEASE);
        if (Build.VERSION.SDK_INT >= 26) {
            PackageInfo wv = WebView.getCurrentWebViewPackage();
            if (wv != null) r.put("webview", wv.versionName);
        }
        PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
        if (pm != null) r.put("screen_on", pm.isInteractive());
        String err = lastError != null ? lastError : getSharedPreferences("lumi_kiosk", MODE_PRIVATE).getString("last_error", null);
        if (err != null) r.put("error", err);
        if (prefs.unlockedLocally()) r.put("unlocked_locally", true);
        return r;
    }

    /** Applies the server's answer. UI thread. */
    private void apply(JSONObject state, int gen) {
        if (!alive(gen) || isDestroyed()) return;
        int rev = state.optInt("rev");
        boolean lock = state.optBoolean("lock");
        if (prefs.unlockedLocally()) {
            if (!lock) prefs.setUnlockedLocally(false); // the server agreed
            else lock = false; // not yet seen by the server: stay unlocked
        }
        JSONObject pin = state.optJSONObject("unlock_pin");
        prefs.setPinVerifier(pin == null ? null : pin.toString());
        prefs.setLockDesired(lock);
        applyLock(rev);

        int brightness = state.isNull("brightness") ? -1 : state.optInt("brightness", -1);
        if (brightness != prefs.brightness()) {
            prefs.setBrightness(brightness);
            applyBrightness();
        }

        String server = prefs.serverUrl();
        JSONObject device = state.optJSONObject("device");
        String token = state.isNull("display_token") ? null : state.optString("display_token", null);
        if (device == null) {
            if (prefs.displayDevice() != null || displayLoaded) {
                prefs.setDisplayDevice(null);
                clearDisplay();
            }
            String name = state.optString("name");
            if (!state.optBoolean("approved")) {
                status(getString(R.string.waiting_approval), getString(R.string.waiting_approval_detail, name, state.optString("kiosk_id")), false, true);
            } else {
                status(getString(R.string.waiting_device), getString(R.string.waiting_device_detail, name), false, true);
            }
        } else if (token != null) {
            prefs.setDisplayDevice(device.optString("id"));
            loadDisplay(server, token);
        } else if (!displayLoaded || !server.equals(loadedServer)) {
            loadDisplay(server, null);
        }

        JSONArray commands = state.optJSONArray("commands");
        if (commands != null) {
            for (int i = 0; i < commands.length(); i++) {
                JSONObject c = commands.optJSONObject(i);
                if (c != null) run(c.optString("type"));
            }
        }
        prefs.setRev(rev);
    }

    private void run(String command) {
        switch (command) {
            case "reload":
                if (displayLoaded) web.reload();
                break;
            case "restart_app":
                ui.post(this::recreate);
                break;
            case "update":
                // Without device owner Android shows an install dialog, which a pinned screen hides.
                // The new version pins itself again when it starts.
                if (!KioskLock.isDeviceOwner(this) && KioskLock.isLocked(this)) KioskLock.unlock(this);
                bg.execute(this::selfUpdate);
                break;
            case "release":
                workerGen++;
                KioskLock.release(this);
                prefs.clearAll();
                clearDisplay();
                title.setText(R.string.released);
                detail.setText(R.string.released_detail);
                spinner.setVisibility(View.GONE);
                buttons.removeAllViews();
                buttons.addView(button(R.string.reconnect, v -> recreate()));
                buttons.addView(button(R.string.android_settings, v -> openSettings(Settings.ACTION_SETTINGS)));
                buttons.setVisibility(View.VISIBLE);
                overlay.setVisibility(View.VISIBLE);
                break;
            default:
                Log.w(TAG, "unknown command " + command);
        }
    }

    private void selfUpdate() {
        try {
            File apk = new File(getCacheDir(), "lumi-kiosk-update.apk");
            http.download(prefs.serverUrl() + "/APP/lumi-kiosk.apk", apk);
            Updater.install(this, apk);
        } catch (Exception e) {
            lastError = "update: " + e;
            Log.w(TAG, "update", e);
        }
    }

    // ------------------------------------------------------------------ local unlock & menu
    private void onCornerGesture() {
        if (!KioskLock.isLocked(this) && !prefs.lockDesired()) {
            showMenu();
            return;
        }
        EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        input.setHint(R.string.unlock_hint);
        FrameLayout box = new FrameLayout(this);
        box.setPadding(dp(20), dp(8), dp(20), 0);
        box.addView(input);
        AlertDialog dialog = new AlertDialog.Builder(this)
                .setTitle(R.string.unlock_title)
                .setView(box)
                .setPositiveButton(R.string.unlock, null)
                .setNegativeButton(R.string.cancel, null)
                .create();
        dialog.setOnShowListener(d -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            String secret = input.getText().toString();
            if (secret.isEmpty()) return;
            if (pinMatches(secret)) {
                dialog.dismiss();
                unlockHere();
                return;
            }
            String server = prefs.serverUrl();
            String token = prefs.kioskToken();
            if (server == null || token == null) {
                input.setError(getString(R.string.unlock_offline));
                return;
            }
            v.setEnabled(false);
            bg.execute(() -> {
                String error = null;
                try {
                    http.postJson(server + "/api/kiosk/unlock", token, new JSONObject().put("secret", secret), 15000);
                } catch (Http.HttpError e) {
                    error = getString(R.string.unlock_wrong);
                } catch (Exception e) {
                    error = getString(R.string.unlock_offline);
                }
                final String err = error;
                ui.post(() -> {
                    v.setEnabled(true);
                    if (err != null) input.setError(err);
                    else {
                        dialog.dismiss();
                        unlockHere();
                    }
                });
            });
        }));
        dialog.show();
    }

    private void unlockHere() {
        prefs.setUnlockedLocally(true);
        prefs.setLockDesired(false);
        KioskLock.unlock(this);
        showMenu();
    }

    private boolean pinMatches(String pin) {
        String json = prefs.pinVerifier();
        if (json == null || !pin.matches("\\d{4,12}")) return false;
        try {
            JSONObject v = new JSONObject(json);
            byte[] salt = hex(v.getString("salt"));
            PBEKeySpec spec = new PBEKeySpec(pin.toCharArray(), salt, v.optInt("iterations", 20000), 160);
            byte[] got = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA1").generateSecret(spec).getEncoded();
            return MessageDigest.isEqual(got, hex(v.getString("hash")));
        } catch (Exception e) {
            return false;
        }
    }

    private static byte[] hex(String s) {
        byte[] out = new byte[s.length() / 2];
        for (int i = 0; i < out.length; i++) out[i] = (byte) Integer.parseInt(s.substring(i * 2, i * 2 + 2), 16);
        return out;
    }

    private void showMenu() {
        String[] items = {
                getString(R.string.reload),
                getString(R.string.retry),
                getString(R.string.manual),
                getString(R.string.wifi),
                getString(R.string.android_settings),
        };
        new AlertDialog.Builder(this)
                .setTitle(getString(R.string.menu_title) + " · " + BuildConfig.VERSION_NAME + (prefs.kioskId() != null ? " · " + prefs.kioskId() : ""))
                .setItems(items, (d, which) -> {
                    switch (which) {
                        case 0:
                            if (displayLoaded) web.reload();
                            else recreate();
                            break;
                        case 1:
                            searchAgain();
                            break;
                        case 2:
                            askServerAddress();
                            break;
                        case 3:
                            openSettings(Settings.ACTION_WIFI_SETTINGS);
                            break;
                        default:
                            openSettings(Settings.ACTION_SETTINGS);
                    }
                })
                .setNegativeButton(R.string.close, null)
                .show();
    }

    /** Looks for the server again (it may have a new address). Keeps the pinned identity. */
    private void searchAgain() {
        prefs.setServerUrl(null);
        if (!displayLoaded) status(getString(R.string.searching), "", true, false);
        startWorker();
    }

    private void askServerAddress() {
        EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setHint(R.string.manual_hint);
        if (prefs.serverUrl() != null) input.setText(prefs.serverUrl());
        FrameLayout box = new FrameLayout(this);
        box.setPadding(dp(20), dp(8), dp(20), 0);
        box.addView(input);
        AlertDialog dialog = new AlertDialog.Builder(this)
                .setTitle(R.string.manual_title)
                .setView(box)
                .setPositiveButton(android.R.string.ok, null)
                .setNegativeButton(R.string.cancel, null)
                .create();
        dialog.setOnShowListener(d -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            String raw = input.getText().toString().trim().replaceAll("/+$", "");
            if (raw.isEmpty()) return;
            final String url = raw.contains("://") ? raw : "https://" + raw;
            v.setEnabled(false);
            bg.execute(() -> {
                boolean ok;
                try {
                    ok = new JSONObject(new String(http.getBytes(url + "/api/kiosk/hello", true, 5000), "UTF-8")).optBoolean("lumi");
                } catch (Exception e) {
                    ok = false;
                }
                final boolean found = ok;
                ui.post(() -> {
                    v.setEnabled(true);
                    if (!found) {
                        input.setError(getString(R.string.manual_invalid));
                        return;
                    }
                    dialog.dismiss();
                    // A server chosen by hand: forget the old identity and trust this one.
                    prefs.forgetServer();
                    clearDisplay();
                    bg.execute(() -> {
                        try {
                            discovery.pinIdentity(url);
                        } catch (Exception e) {
                            Log.w(TAG, "pin", e);
                        }
                        prefs.setServerUrl(url);
                        ui.post(this::startWorker);
                    });
                });
            });
        }));
        dialog.show();
    }
}
