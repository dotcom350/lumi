package com.lumi.kiosk;

import android.Manifest;
import android.app.Activity;
import android.app.ActivityManager;
import android.app.admin.DevicePolicyManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.os.BatteryManager;
import android.os.Build;
import android.provider.Settings;
import android.util.Log;

/**
 * Locks the tablet to this app.
 *
 * As device owner (set once with adb) the lock is complete and needs no confirmation:
 * lock task mode with no home, recents, notifications or status bar, no keyguard, this
 * app as the permanent home screen, and the screen kept on while charging.
 *
 * Without device owner Android only offers screen pinning: it asks the user once to
 * confirm, and a long press on back + recents releases it.
 */
final class KioskLock {
    private static final String TAG = "LumiKiosk";

    private KioskLock() {
    }

    static ComponentName admin(Context c) {
        return new ComponentName(c, AdminReceiver.class);
    }

    static DevicePolicyManager dpm(Context c) {
        return (DevicePolicyManager) c.getSystemService(Context.DEVICE_POLICY_SERVICE);
    }

    static boolean isDeviceOwner(Context c) {
        DevicePolicyManager dpm = dpm(c);
        return dpm != null && dpm.isDeviceOwnerApp(c.getPackageName());
    }

    static boolean isLocked(Context c) {
        ActivityManager am = (ActivityManager) c.getSystemService(Context.ACTIVITY_SERVICE);
        return am != null && am.getLockTaskModeState() != ActivityManager.LOCK_TASK_MODE_NONE;
    }

    static String mode(Context c) {
        ActivityManager am = (ActivityManager) c.getSystemService(Context.ACTIVITY_SERVICE);
        int state = am == null ? ActivityManager.LOCK_TASK_MODE_NONE : am.getLockTaskModeState();
        if (state == ActivityManager.LOCK_TASK_MODE_LOCKED) return "locked";
        if (state == ActivityManager.LOCK_TASK_MODE_PINNED) return "pinned";
        return "none";
    }

    /** Device-owner housekeeping that does not depend on the lock: microphone for the
     *  assistant and the screen kept on while plugged in. */
    static void prepare(Context c) {
        if (!isDeviceOwner(c)) return;
        DevicePolicyManager dpm = dpm(c);
        ComponentName admin = admin(c);
        try {
            dpm.setPermissionGrantState(admin, c.getPackageName(), Manifest.permission.RECORD_AUDIO,
                    DevicePolicyManager.PERMISSION_GRANT_STATE_GRANTED);
            dpm.setPermissionGrantState(admin, c.getPackageName(), Manifest.permission.CAMERA,
                    DevicePolicyManager.PERMISSION_GRANT_STATE_GRANTED);
            dpm.setGlobalSetting(admin, Settings.Global.STAY_ON_WHILE_PLUGGED_IN,
                    String.valueOf(BatteryManager.BATTERY_PLUGGED_AC | BatteryManager.BATTERY_PLUGGED_USB | BatteryManager.BATTERY_PLUGGED_WIRELESS));
        } catch (RuntimeException e) {
            Log.w(TAG, "prepare", e);
        }
    }

    /** Must run while the activity is in the foreground. */
    static void lock(Activity a) {
        if (isDeviceOwner(a)) {
            DevicePolicyManager dpm = dpm(a);
            ComponentName admin = admin(a);
            try {
                dpm.setLockTaskPackages(admin, new String[]{a.getPackageName()});
                if (Build.VERSION.SDK_INT >= 28) dpm.setLockTaskFeatures(admin, DevicePolicyManager.LOCK_TASK_FEATURE_NONE);
                dpm.setStatusBarDisabled(admin, true);
                dpm.setKeyguardDisabled(admin, true);
                IntentFilter home = new IntentFilter(Intent.ACTION_MAIN);
                home.addCategory(Intent.CATEGORY_HOME);
                home.addCategory(Intent.CATEGORY_DEFAULT);
                dpm.addPersistentPreferredActivity(admin, home, new ComponentName(a, MainActivity.class));
            } catch (RuntimeException e) {
                Log.w(TAG, "lock policies", e);
            }
        }
        if (!isLocked(a)) {
            try {
                a.startLockTask();
            } catch (RuntimeException e) {
                Log.w(TAG, "startLockTask", e);
            }
        }
    }

    static void unlock(Activity a) {
        if (isLocked(a)) {
            try {
                a.stopLockTask();
            } catch (RuntimeException e) {
                Log.w(TAG, "stopLockTask", e);
            }
        }
        if (isDeviceOwner(a)) {
            DevicePolicyManager dpm = dpm(a);
            ComponentName admin = admin(a);
            try {
                dpm.setStatusBarDisabled(admin, false);
                dpm.setKeyguardDisabled(admin, false);
                dpm.clearPackagePersistentPreferredActivities(admin, a.getPackageName());
                dpm.setLockTaskPackages(admin, new String[0]);
            } catch (RuntimeException e) {
                Log.w(TAG, "unlock policies", e);
            }
        }
    }

    /** Gives the tablet back: unlocked and no longer device owner, so the app can be uninstalled. */
    @SuppressWarnings("deprecation")
    static void release(Activity a) {
        unlock(a);
        if (isDeviceOwner(a)) {
            try {
                dpm(a).clearDeviceOwnerApp(a.getPackageName());
            } catch (RuntimeException e) {
                Log.w(TAG, "clearDeviceOwnerApp", e);
            }
        }
    }
}
