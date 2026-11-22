package com.storelimitless.mobile

import android.app.job.JobInfo
import android.app.job.JobScheduler
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log

/**
 * Keeps the WebView-owned upload queue alive while the app is backgrounded.
 *
 * Android 14+ uses a User-Initiated Data Transfer Job. Older Android releases
 * use a dataSync foreground service. The state is deliberately a boolean:
 * the web app owns one aggregate queue and calls begin/finish on its transitions.
 */
internal object MobileTransferScheduler {
    private const val TAG = "StoreLimitlessTransfer"
    private const val PREFS = "storelimitless_transfer_state"
    private const val ACTIVE = "active"
    private const val JOB_ID = 44021

    @Synchronized
    fun begin(context: Context) {
        val app = context.applicationContext
        app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(ACTIVE, true)
            .commit()
        startOrSchedule(app)
    }

    @Synchronized
    fun finish(context: Context) {
        val app = context.applicationContext
        app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(ACTIVE, false)
            .commit()

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            app.getSystemService(JobScheduler::class.java)?.cancel(JOB_ID)
        } else {
            // Do not launch a foreground service just to stop it. Android may
            // reject a background FGS start even though the desired action is stop.
            app.stopService(Intent(app, MobileTransferForegroundService::class.java))
        }
    }

    fun hasActiveTransfers(context: Context): Boolean {
        return context.applicationContext
            .getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getBoolean(ACTIVE, false)
    }

    @Synchronized
    fun restoreActiveState(context: Context) {
        val app = context.applicationContext
        if (hasActiveTransfers(app)) startOrSchedule(app)
    }

    private fun startOrSchedule(context: Context) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            try {
                val scheduler = context.getSystemService(JobScheduler::class.java)
                    ?: throw IllegalStateException("JobScheduler is unavailable")
                val job = JobInfo.Builder(
                    JOB_ID,
                    ComponentName(context, MobileTransferJobService::class.java)
                )
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                    .setUserInitiated(true)
                    .build()
                val result = scheduler.schedule(job)
                if (result == JobScheduler.RESULT_SUCCESS) {
                    Log.i(TAG, "Scheduled Android user-initiated transfer job")
                    return
                }
                Log.w(TAG, "Android rejected the transfer job (result=$result)")
            } catch (error: Exception) {
                Log.e(TAG, "Could not schedule a user-initiated transfer job", error)
            }
        }

        startLegacyForegroundService(context, MobileTransferForegroundService.ACTION_START)
    }

    private fun startLegacyForegroundService(context: Context, action: String) {
        val intent = Intent(context, MobileTransferForegroundService::class.java).setAction(action)
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        } catch (error: Exception) {
            Log.e(TAG, "Could not start the legacy transfer service", error)
        }
    }
}
