package com.lumi.kiosk;

import android.content.Context;
import android.media.AudioDeviceInfo;
import android.media.AudioManager;
import android.os.Build;
import android.os.Handler;
import android.util.Log;

/**
 * Keeps sound on a Bluetooth speaker while the page holds the microphone.
 *
 * The WebView opens the microphone with echo cancellation, which puts Android in "call" mode
 * (MODE_IN_COMMUNICATION). In that mode sound only goes to a hands-free (call) device or the
 * tablet's own speaker, never to a music Bluetooth speaker (A2DP), so a speaker paired to the
 * tablet stays silent. While such a speaker (or a USB / wired output) is connected, this puts
 * the audio mode back to normal, so replies and music play through it.
 */
final class AudioRoute {
    private static final String TAG = "LumiAudio";
    private static final long EVERY_MS = 1500;

    private final AudioManager am;
    private final Handler ui;
    private boolean running;
    private boolean external;

    AudioRoute(Context context, Handler ui) {
        this.am = (AudioManager) context.getSystemService(Context.AUDIO_SERVICE);
        this.ui = ui;
    }

    void start() {
        if (running || am == null) return;
        running = true;
        ui.post(tick);
    }

    void stop() {
        running = false;
        ui.removeCallbacks(tick);
    }

    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            if (!running) return;
            try {
                check();
            } catch (RuntimeException e) {
                Log.w(TAG, "audio route check failed", e);
            }
            ui.postDelayed(this, EVERY_MS);
        }
    };

    private void check() {
        boolean ext = hasExternalSpeaker();
        if (ext != external) {
            external = ext;
            Log.i(TAG, ext ? "external speaker connected: keeping media audio mode" : "external speaker gone");
        }
        if (!ext || am.getMode() == AudioManager.MODE_NORMAL) return;
        if (Build.VERSION.SDK_INT >= 31) am.clearCommunicationDevice();
        am.setSpeakerphoneOn(false);
        am.setMode(AudioManager.MODE_NORMAL);
        Log.i(TAG, "audio mode reset to normal so sound plays on the external speaker");
    }

    private boolean hasExternalSpeaker() {
        for (AudioDeviceInfo d : am.getDevices(AudioManager.GET_DEVICES_OUTPUTS)) {
            int t = d.getType();
            if (t == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP
                    || t == AudioDeviceInfo.TYPE_USB_DEVICE || t == AudioDeviceInfo.TYPE_USB_HEADSET
                    || t == AudioDeviceInfo.TYPE_WIRED_HEADPHONES || t == AudioDeviceInfo.TYPE_WIRED_HEADSET
                    || t == AudioDeviceInfo.TYPE_AUX_LINE) {
                return true;
            }
            if (Build.VERSION.SDK_INT >= 31 && (t == AudioDeviceInfo.TYPE_BLE_SPEAKER || t == AudioDeviceInfo.TYPE_BLE_HEADSET)) {
                return true;
            }
        }
        return false;
    }
}
