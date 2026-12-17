package com.lumi.kiosk;

import android.app.admin.DeviceAdminReceiver;

/** Device admin component; made device owner with
 *  adb shell dpm set-device-owner com.lumi.kiosk/.AdminReceiver */
public class AdminReceiver extends DeviceAdminReceiver {
}
