package com.lumi.kiosk;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import android.util.Log;

/** Result of a self-update. Without device owner, Android asks the user to confirm. */
public class InstallReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT);
            if (confirm != null) {
                confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                try {
                    context.startActivity(confirm);
                } catch (RuntimeException e) {
                    Log.w("LumiKiosk", "cannot show install confirmation", e);
                }
            }
        } else if (status != PackageInstaller.STATUS_SUCCESS) {
            Log.w("LumiKiosk", "update failed: " + intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE));
            context.getSharedPreferences("lumi_kiosk", Context.MODE_PRIVATE).edit()
                    .putString("last_error", "update failed: " + intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)).apply();
        }
    }
}
