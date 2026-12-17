package com.lumi.kiosk;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;

import org.json.JSONObject;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorCompletionService;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * Finds the Lumi server on the local network: the last known address first, then every
 * host of the tablet's subnet on the usual ports, asking each GET /api/kiosk/hello.
 */
final class Discovery {
    interface Progress {
        void scanning(String range);
    }

    /** HTTPS first: browsers only allow the microphone on secure origins. */
    private static final int[] PORTS = {443, 8443, 8080, 80};
    private static final int CONNECT_TIMEOUT_MS = 350;
    private static final int THREADS = 64;

    private final Context context;
    private final Prefs prefs;
    private final Trust trust;
    private final Http http;

    Discovery(Context context, Prefs prefs, Trust trust, Http http) {
        this.context = context.getApplicationContext();
        this.prefs = prefs;
        this.trust = trust;
        this.http = http;
    }

    /** The tablet's own IPv4 address and prefix length, or null without a network. */
    static int[] localIpv4(Context context) {
        ConnectivityManager cm = (ConnectivityManager) context.getSystemService(Context.CONNECTIVITY_SERVICE);
        if (cm == null) return null;
        Network n = cm.getActiveNetwork();
        LinkProperties lp = n == null ? null : cm.getLinkProperties(n);
        if (lp == null) return null;
        for (LinkAddress la : lp.getLinkAddresses()) {
            InetAddress a = la.getAddress();
            if (a instanceof Inet4Address && !a.isLoopbackAddress()) {
                byte[] b = a.getAddress();
                int ip = ((b[0] & 0xff) << 24) | ((b[1] & 0xff) << 16) | ((b[2] & 0xff) << 8) | (b[3] & 0xff);
                return new int[]{ip, la.getPrefixLength()};
            }
        }
        return null;
    }

    static String ipString(int ip) {
        return ((ip >>> 24) & 0xff) + "." + ((ip >>> 16) & 0xff) + "." + ((ip >>> 8) & 0xff) + "." + (ip & 0xff);
    }

    /** Blocking. Returns the server's base URL, or null. */
    String find(Progress progress) {
        String saved = prefs.serverUrl();
        if (saved != null && accepts(saved)) return saved;

        int[] local = localIpv4(context);
        if (local == null) return null;
        int prefix = Math.max(local[1], 22); // at most 1022 hosts; bigger networks: our /22
        if (prefix > 30) prefix = 24;
        int mask = prefix == 0 ? 0 : -1 << (32 - prefix);
        int network = local[0] & mask;
        int broadcast = network | ~mask;
        progress.scanning(ipString(network) + "/" + prefix);

        List<Integer> hosts = new ArrayList<>();
        // Nearest addresses first: servers usually sit close to the tablet or at the low end.
        for (int d = 1; d <= broadcast - network; d++) {
            for (int h : new int[]{local[0] - d, local[0] + d}) {
                if (h > network && h < broadcast && !hosts.contains(h)) hosts.add(h);
            }
            if (hosts.size() >= broadcast - network - 1) break;
        }

        ExecutorService pool = Executors.newFixedThreadPool(THREADS);
        ExecutorCompletionService<String> done = new ExecutorCompletionService<>(pool);
        List<Future<String>> futures = new ArrayList<>();
        for (int h : hosts) {
            final String ip = ipString(h);
            futures.add(done.submit(() -> probeHost(ip)));
        }
        String found = null;
        try {
            for (int i = 0; i < futures.size() && found == null; i++) {
                Future<String> f = done.poll(60, TimeUnit.SECONDS);
                if (f == null) break;
                try {
                    found = f.get();
                } catch (Exception ignored) {
                    // host failed
                }
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } finally {
            pool.shutdownNow();
        }
        return found;
    }

    private String probeHost(String ip) {
        for (int port : PORTS) {
            if (Thread.currentThread().isInterrupted()) return null;
            try (Socket s = new Socket()) {
                s.connect(new InetSocketAddress(ip, port), CONNECT_TIMEOUT_MS);
            } catch (Exception e) {
                continue;
            }
            boolean tls = port == 443 || port == 8443;
            String base = (tls ? "https://" : "http://") + ip + ((port == 443 || port == 80) ? "" : ":" + port);
            if (accepts(base)) return base;
        }
        return null;
    }

    /** Whether `base` is a Lumi server this tablet may use. Once a CA or certificate is
     *  pinned, only a server proving it holds that identity is accepted. */
    boolean accepts(String base) {
        try {
            JSONObject hello = http.getJson(base + "/api/kiosk/hello", true, 2500);
            if (!hello.optBoolean("lumi")) return false;
        } catch (Exception e) {
            return false;
        }
        if (!base.startsWith("https://")) return true;
        if (prefs.caPem() == null && prefs.leafPin() == null) return true; // first contact
        try {
            http.getJson(base + "/api/kiosk/hello", false, 4000);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /** First contact with an HTTPS server: remember who it is. */
    void pinIdentity(String base) throws Exception {
        if (!base.startsWith("https://") || prefs.caPem() != null || prefs.leafPin() != null) return;
        android.net.Uri uri = android.net.Uri.parse(base);
        int port = uri.getPort() > 0 ? uri.getPort() : 443;
        X509Certificate[] chain = Trust.fetchChain(uri.getHost(), port);
        String auth = chain[0].getPublicKey().getAlgorithm().equals("EC") ? "ECDHE_ECDSA" : "ECDHE_RSA";
        try {
            Trust.systemManager().checkServerTrusted(chain, auth);
            return; // publicly trusted certificate: nothing to pin
        } catch (Exception ignored) {
            // private certificate
        }
        try {
            byte[] pem = http.getBytes(base + "/APP/lumi-ca.crt", true, 4000);
            X509Certificate ca = Trust.parse(pem);
            Trust.caManager(ca).checkServerTrusted(chain, auth); // the CA really issued this server's certificate
            prefs.setCaPem(Trust.toPem(ca));
            return;
        } catch (Exception ignored) {
            // no CA published, or not the issuer
        }
        prefs.setLeafPin(Prefs.sha256Hex(chain[0].getEncoded()));
    }
}
