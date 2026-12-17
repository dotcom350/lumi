package com.lumi.kiosk;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.security.cert.CertificateException;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;

import javax.net.ssl.HostnameVerifier;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSession;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;
import javax.net.ssl.TrustManager;
import javax.net.ssl.TrustManagerFactory;
import javax.net.ssl.X509TrustManager;

/**
 * Which HTTPS servers the app trusts.
 *
 * 1. Certificates the system trusts (a public domain with Let's Encrypt).
 * 2. Certificates issued by the Lumi server's own CA (Caddy's local root, served at
 *    /APP/lumi-ca.crt), pinned the first time the tablet finds the server. Caddy renews
 *    its leaf certificate every few hours; the root stays for years.
 * 3. When the server publishes no CA: its exact certificate, pinned the same way.
 *
 * The web view reports certificates it does not trust; {@link #verifyLeaf} accepts one
 * only if a fresh native TLS handshake to the same server, checked with these rules,
 * presents exactly that certificate.
 */
final class Trust {
    private final Prefs prefs;
    private final Set<String> verifiedLeaves = Collections.synchronizedSet(new HashSet<>());

    Trust(Prefs prefs) {
        this.prefs = prefs;
    }

    // ------------------------------------------------------------------ certificates
    static X509Certificate parse(byte[] pemOrDer) throws CertificateException {
        return (X509Certificate) CertificateFactory.getInstance("X.509").generateCertificate(new ByteArrayInputStream(pemOrDer));
    }

    static String toPem(X509Certificate cert) throws CertificateException {
        String b64 = android.util.Base64.encodeToString(cert.getEncoded(), android.util.Base64.NO_WRAP);
        StringBuilder sb = new StringBuilder("-----BEGIN CERTIFICATE-----\n");
        for (int i = 0; i < b64.length(); i += 64) sb.append(b64, i, Math.min(b64.length(), i + 64)).append('\n');
        return sb.append("-----END CERTIFICATE-----\n").toString();
    }

    private static X509TrustManager managerFor(KeyStore anchors) {
        try {
            TrustManagerFactory f = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());
            f.init(anchors);
            for (TrustManager tm : f.getTrustManagers()) if (tm instanceof X509TrustManager) return (X509TrustManager) tm;
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
        throw new IllegalStateException("no X509TrustManager");
    }

    static X509TrustManager systemManager() {
        return managerFor(null);
    }

    static X509TrustManager caManager(X509Certificate ca) {
        try {
            KeyStore ks = KeyStore.getInstance(KeyStore.getDefaultType());
            ks.load(null, null);
            ks.setCertificateEntry("lumi-ca", ca);
            return managerFor(ks);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    X509Certificate pinnedCa() {
        String pem = prefs.caPem();
        if (pem == null) return null;
        try {
            return parse(pem.getBytes(StandardCharsets.US_ASCII));
        } catch (CertificateException e) {
            return null;
        }
    }

    /** True when the chain is trusted through the pinned CA or the pinned certificate (not the system). */
    boolean pinnedTrusts(X509Certificate[] chain, String authType) {
        if (chain == null || chain.length == 0) return false;
        X509Certificate ca = pinnedCa();
        if (ca != null) {
            try {
                caManager(ca).checkServerTrusted(chain, authType);
                return true;
            } catch (CertificateException ignored) {
                // fall through
            }
        }
        String leaf = prefs.leafPin();
        try {
            return leaf != null && leaf.equals(Prefs.sha256Hex(chain[0].getEncoded()));
        } catch (CertificateException e) {
            return false;
        }
    }

    // ------------------------------------------------------------------ TLS plumbing
    /** Trust manager for talking to the paired server. */
    X509TrustManager serverManager() {
        final X509TrustManager system = systemManager();
        return new X509TrustManager() {
            @Override
            public void checkClientTrusted(X509Certificate[] chain, String authType) throws CertificateException {
                throw new CertificateException("client certificates are not used");
            }

            @Override
            public void checkServerTrusted(X509Certificate[] chain, String authType) throws CertificateException {
                try {
                    system.checkServerTrusted(chain, authType);
                } catch (CertificateException e) {
                    if (!pinnedTrusts(chain, authType)) throw e;
                }
            }

            @Override
            public X509Certificate[] getAcceptedIssuers() {
                return system.getAcceptedIssuers();
            }
        };
    }

    /** Certificates from Lumi's private CA name the server's configured address (LUMI_DOMAIN),
     *  which may differ from the address the tablet found it at: the CA is private to that
     *  server, so its certificates are accepted for any host. */
    HostnameVerifier serverHostnames() {
        final HostnameVerifier standard = HttpsURLConnection.getDefaultHostnameVerifier();
        return (host, session) -> {
            if (standard.verify(host, session)) return true;
            try {
                java.security.cert.Certificate[] peer = session.getPeerCertificates();
                X509Certificate[] chain = Arrays.copyOf(peer, peer.length, X509Certificate[].class);
                return pinnedTrusts(chain, chain[0].getPublicKey().getAlgorithm().equals("EC") ? "ECDHE_ECDSA" : "ECDHE_RSA");
            } catch (Exception e) {
                return false;
            }
        };
    }

    SSLSocketFactory serverSockets() {
        return socketFactory(serverManager());
    }

    static SSLSocketFactory socketFactory(X509TrustManager tm) {
        try {
            SSLContext ctx = SSLContext.getInstance("TLS");
            ctx.init(null, new TrustManager[]{tm}, null);
            return ctx.getSocketFactory();
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    /** Discovery only: reads the public /api/kiosk/hello and the CA certificate, nothing secret. */
    static final X509TrustManager TRUST_ALL = new X509TrustManager() {
        @Override
        public void checkClientTrusted(X509Certificate[] chain, String authType) {
        }

        @Override
        public void checkServerTrusted(X509Certificate[] chain, String authType) {
        }

        @Override
        public X509Certificate[] getAcceptedIssuers() {
            return new X509Certificate[0];
        }
    };

    static final HostnameVerifier ANY_HOST = (host, session) -> true;

    /** The certificate chain a server presents, without judging it. */
    static X509Certificate[] fetchChain(String host, int port) throws IOException {
        try (SSLSocket s = (SSLSocket) socketFactory(TRUST_ALL).createSocket()) {
            s.connect(new java.net.InetSocketAddress(host, port), 4000);
            s.setSoTimeout(6000);
            s.startHandshake();
            java.security.cert.Certificate[] peer = s.getSession().getPeerCertificates();
            return Arrays.copyOf(peer, peer.length, X509Certificate[].class);
        }
    }

    // ------------------------------------------------------------------ web view
    /** Blocking: call off the UI thread. */
    boolean verifyLeaf(String host, int port, byte[] leafDer) {
        if (leafDer == null) return false;
        String fp = Prefs.sha256Hex(leafDer);
        if (verifiedLeaves.contains(fp)) return true;
        try (SSLSocket s = (SSLSocket) serverSockets().createSocket()) {
            s.connect(new java.net.InetSocketAddress(host, port), 4000);
            s.setSoTimeout(6000);
            s.startHandshake(); // throws unless serverManager() trusts the chain
            SSLSession session = s.getSession();
            if (!serverHostnames().verify(host, session)) return false;
            byte[] presented = session.getPeerCertificates()[0].getEncoded();
            if (Arrays.equals(presented, leafDer)) {
                verifiedLeaves.add(fp);
                return true;
            }
        } catch (Exception ignored) {
            // untrusted or unreachable
        }
        return false;
    }
}
