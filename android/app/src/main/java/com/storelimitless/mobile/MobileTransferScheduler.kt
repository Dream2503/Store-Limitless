package com.storelimitless.mobile

import android.app.job.JobInfo
import android.app.job.JobScheduler
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log

/**
 * Keeps user-started uploads/downloads alive when the Activity is backgrounded.
 *
 * Android 14+ uses a User-Initiated Data Transfer Job. Older Android releases use
 * a dataSync foreground service because UIDT jobs do not exist before API 34.
 */
internal object MobileTransferScheduler {
    private const val TAG = "StoreLimitlessTransfer"
    private const val PREFS = "storelimitless_transfer_state"
    private const val ACTIVE_COUNT = "active_count"
    private const val JOB_ID = 44021

    @Synchronized
    fun begin(context: Context) {
        val app = context.applicationContext
        val preferences = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val count = preferences.getInt(ACTIVE_COUNT, 0)
        preferences.edit().putInt(ACTIVE_COUNT, count + 1).commit()

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            try {
                val scheduler = app.getSystemService(JobScheduler::class.java)
                    ?: throw IllegalStateException("JobScheduler is unavailable")
                val job = JobInfo.Builder(
                    JOB_ID,
                    ComponentName(app, MobileTransferJobService::class.java)
                )
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                    .setUserInitiated(true)
                    .setEstimatedNetworkBytes(0L, 0L)
                    .build()
                val result = scheduler.schedule(job)
                if (result == JobScheduler.RESULT_SUCCESS) {
                    Log.i(TAG, "Scheduled Android user-initiated transfer job")
                    return
                }
                Log.w(TAG, "Android rejected the transfer job; falling back to foreground service")
            } catch (error: Exception) {
                Log.w(TAG, "Could not schedule a user-initiated transfer job", error)
            }
        }

        startLegacyForegroundService(app, MobileTransferForegroundService.ACTION_START)
    }

    @Synchronized
    fun finish(context: Context) {
        val app = context.applicationContext
        val preferences = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val count = (preferences.getInt(ACTIVE_COUNT, 0) - 1).coerceAtLeast(0)
        preferences.edit().putInt(ACTIVE_COUNT, count).commit()

        if (count != 0) return

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            app.getSystemService(JobScheduler::class.java)?.cancel(JOB_ID)
        } else {
            startLegacyForegroundService(app, MobileTransferForegroundService.ACTION_STOP)
        }
    }

    fun hasActiveTransfers(context: Context): Boolean {
        return context.applicationContext
            .getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getInt(ACTIVE_COUNT, 0) > 0
    }

    @Synchronized
    fun restoreActiveState(context: Context) {
        if (!hasActiveTransfers(context) || Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) return
        startLegacyForegroundService(context.applicationContext, MobileTransferForegroundService.ACTION_START)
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
