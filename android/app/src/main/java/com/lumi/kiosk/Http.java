package com.lumi.kiosk;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

import javax.net.ssl.HttpsURLConnection;

/** Small JSON-over-HTTP client with the app's TLS policy. */
final class Http {
    static final class HttpError extends IOException {
        final int code;

        HttpError(int code, String message) {
            super("HTTP " + code + ": " + message);
            this.code = code;
        }
    }

    private final Trust trust;

    Http(Trust trust) {
        this.trust = trust;
    }

    private HttpURLConnection open(String url, boolean trustAll, int connectMs, int readMs) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        if (c instanceof HttpsURLConnection) {
            HttpsURLConnection s = (HttpsURLConnection) c;
            if (trustAll) {
                s.setSSLSocketFactory(Trust.socketFactory(Trust.TRUST_ALL));
                s.setHostnameVerifier(Trust.ANY_HOST);
            } else {
                s.setSSLSocketFactory(trust.serverSockets());
                s.setHostnameVerifier(trust.serverHostnames());
            }
        }
        c.setConnectTimeout(connectMs);
        c.setReadTimeout(readMs);
        c.setInstanceFollowRedirects(false);
        c.setUseCaches(false);
        c.setRequestProperty("User-Agent", "LumiKiosk/" + BuildConfig.VERSION_NAME);
        return c;
    }

    private static byte[] readAll(InputStream in) throws IOException {
        if (in == null) return new byte[0];
        try (InputStream is = in) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = is.read(buf)) > 0) out.write(buf, 0, n);
            return out.toByteArray();
        }
    }

    private static JSONObject json(HttpURLConnection c) throws IOException {
        int code = c.getResponseCode();
        byte[] body = readAll(code >= 400 ? c.getErrorStream() : c.getInputStream());
        String text = new String(body, StandardCharsets.UTF_8);
        if (code < 200 || code >= 300) {
            String detail = text;
            try {
                detail = new JSONObject(text).optString("detail", text);
            } catch (JSONException ignored) {
                // not JSON
            }
            throw new HttpError(code, detail.length() > 200 ? detail.substring(0, 200) : detail);
        }
        try {
            return new JSONObject(text);
        } catch (JSONException e) {
            throw new IOException("Not JSON: " + e.getMessage());
        }
    }

    JSONObject getJson(String url, boolean trustAll, int timeoutMs) throws IOException {
        HttpURLConnection c = open(url, trustAll, timeoutMs, timeoutMs);
        try {
            return json(c);
        } finally {
            c.disconnect();
        }
    }

    byte[] getBytes(String url, boolean trustAll, int timeoutMs) throws IOException {
        HttpURLConnection c = open(url, trustAll, timeoutMs, timeoutMs);
        try {
            int code = c.getResponseCode();
            if (code != 200) throw new HttpError(code, "GET " + url);
            return readAll(c.getInputStream());
        } finally {
            c.disconnect();
        }
    }

    JSONObject postJson(String url, String bearer, JSONObject body, int readTimeoutMs) throws IOException {
        HttpURLConnection c = open(url, false, 8000, readTimeoutMs);
        try {
            c.setRequestMethod("POST");
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "application/json");
            if (bearer != null) c.setRequestProperty("Authorization", "Bearer " + bearer);
            byte[] payload = body.toString().getBytes(StandardCharsets.UTF_8);
            c.setFixedLengthStreamingMode(payload.length);
            try (OutputStream out = c.getOutputStream()) {
                out.write(payload);
            }
            return json(c);
        } finally {
            c.disconnect();
        }
    }

    void download(String url, File target) throws IOException {
        HttpURLConnection c = open(url, false, 10000, 60000);
        try {
            int code = c.getResponseCode();
            if (code != 200) throw new HttpError(code, "GET " + url);
            try (InputStream in = c.getInputStream(); OutputStream out = new FileOutputStream(target)) {
                byte[] buf = new byte[65536];
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            }
        } finally {
            c.disconnect();
        }
    }
}
