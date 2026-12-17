package com.lumi.kiosk;

import android.annotation.SuppressLint;
import android.content.Context;
import android.content.SharedPreferences;
import android.provider.Settings;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.UUID;

/** Everything the app remembers between starts. */
final class Prefs {
    private final SharedPreferences p;
    private final Context context;

    Prefs(Context context) {
        this.context = context.getApplicationContext();
        this.p = this.context.getSharedPreferences("lumi_kiosk", Context.MODE_PRIVATE);
    }

    /** Server base URL, e.g. https://192.168.1.20 (no trailing slash). */
    String serverUrl() { return p.getString("server_url", null); }
    void setServerUrl(String url) { p.edit().putString("server_url", url).apply(); }

    String kioskToken() { return p.getString("kiosk_token", null); }
    String kioskId() { return p.getString("kiosk_id", null); }
    void setKiosk(String id, String token) { p.edit().putString("kiosk_id", id).putString("kiosk_token", token).apply(); }
    void clearKiosk() { p.edit().remove("kiosk_id").remove("kiosk_token").remove("rev").remove("display_device").apply(); }

    /** Device whose display token the web view holds (null: none). */
    String displayDevice() { return p.getString("display_device", null); }
    void setDisplayDevice(String id) { p.edit().putString("display_device", id).apply(); }

    int rev() { return p.getInt("rev", 0); }
    void setRev(int rev) { p.edit().putInt("rev", rev).apply(); }

    /** Last lock state the server asked for: applied at boot, before the server answers. */
    boolean lockDesired() { return p.getBoolean("lock_desired", false); }
    void setLockDesired(boolean v) { p.edit().putBoolean("lock_desired", v).apply(); }

    /** Unlocked on the tablet with the PIN; reported to the server, which then agrees. */
    boolean unlockedLocally() { return p.getBoolean("unlocked_locally", false); }
    void setUnlockedLocally(boolean v) { p.edit().putBoolean("unlocked_locally", v).apply(); }

    /** PBKDF2 verifier of the kiosk PIN (JSON), so the PIN also works offline. */
    String pinVerifier() { return p.getString("pin_verifier", null); }
    void setPinVerifier(String json) { p.edit().putString("pin_verifier", json).apply(); }

    int brightness() { return p.getInt("brightness", -1); }
    void setBrightness(int v) { p.edit().putInt("brightness", v).apply(); }

    /** The server's private CA (Caddy's local root), pinned on first contact. PEM. */
    String caPem() { return p.getString("ca_pem", null); }
    void setCaPem(String pem) { p.edit().putString("ca_pem", pem).apply(); }

    /** Fallback when the server publishes no CA: SHA-256 of its certificate. */
    String leafPin() { return p.getString("leaf_pin", null); }
    void setLeafPin(String hex) { p.edit().putString("leaf_pin", hex).apply(); }

    void forgetServer() {
        p.edit().remove("server_url").remove("ca_pem").remove("leaf_pin").apply();
        clearKiosk();
    }

    void clearAll() {
        String install = installId();
        p.edit().clear().putString("install_id", install).apply();
    }

    /** Stable per tablet (and app signing key), so a reinstall re-enrolls as the same kiosk. */
    @SuppressLint("HardwareIds")
    String installId() {
        String id = p.getString("install_id", null);
        if (id != null) return id;
        String androidId = Settings.Secure.getString(context.getContentResolver(), Settings.Secure.ANDROID_ID);
        String seed = (androidId == null || androidId.isEmpty()) ? UUID.randomUUID().toString() : androidId;
        id = sha256Hex(("lumi-kiosk:" + seed).getBytes(StandardCharsets.UTF_8));
        p.edit().putString("install_id", id).apply();
        return id;
    }

    static String sha256Hex(byte[] data) {
        try {
            byte[] d = MessageDigest.getInstance("SHA-256").digest(data);
            StringBuilder sb = new StringBuilder();
            for (byte b : d) sb.append(String.format("%02x", b));
            return sb.toString();
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }
}
