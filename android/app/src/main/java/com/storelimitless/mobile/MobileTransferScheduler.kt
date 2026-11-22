package com.storelimitless.mobile

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.job.JobInfo
import android.app.job.JobScheduler
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.graphics.Color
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
    private const val NOTIFICATION_CHANNEL_ID = "storelimitless-transfer-updates"
    private const val PROGRESS_NOTIFICATION_ID = 44024
    private const val RESULT_NOTIFICATION_ID = 44025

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
        app.getSystemService(NotificationManager::class.java)?.cancel(PROGRESS_NOTIFICATION_ID)

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            app.getSystemService(JobScheduler::class.java)?.cancel(JOB_ID)
        } else {
            app.stopService(Intent(app, MobileTransferForegroundService::class.java))
        }
    }

    fun updateProgress(context: Context, title: String, detail: String, progress: Int, indeterminate: Boolean = false) {
        val app = context.applicationContext
        createNotificationChannel(app)
        val builder = notificationBuilder(app)
            .setContentTitle(title.take(80))
            .setContentText(detail.take(140))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setCategory(Notification.CATEGORY_PROGRESS)
            .setProgress(100, progress.coerceIn(0, 100), indeterminate)
        app.getSystemService(NotificationManager::class.java)?.notify(PROGRESS_NOTIFICATION_ID, builder.build())
    }

    fun showFinished(context: Context, completed: Int, failed: Int, cancelled: Int) {
        val app = context.applicationContext
        createNotificationChannel(app)
        app.getSystemService(NotificationManager::class.java)?.cancel(PROGRESS_NOTIFICATION_ID)
        val title: String
        val detail: String
        when {
            failed > 0 -> { title = "Transfers finished with errors"; detail = "$completed completed, $failed failed" }
            cancelled > 0 -> { title = "Transfers stopped"; detail = "$completed completed, $cancelled cancelled" }
            else -> { title = "Transfers complete"; detail = if (completed == 1) "Your file transfer is complete." else "$completed transfers completed successfully." }
        }
        val notification = notificationBuilder(app)
            .setContentTitle(title)
            .setContentText(detail)
            .setAutoCancel(true)
            .setOngoing(false)
            .setProgress(0, 0, false)
            .setCategory(Notification.CATEGORY_STATUS)
            .build()
        app.getSystemService(NotificationManager::class.java)?.notify(RESULT_NOTIFICATION_ID, notification)
    }

    private fun notificationBuilder(context: Context): Notification.Builder {
        val launchIntent = context.packageManager.getLaunchIntentForPackage(context.packageName)
        val pendingIntent = launchIntent?.let {
            PendingIntent.getActivity(context, 0, it, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        }
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(context, NOTIFICATION_CHANNEL_ID)
        } else {
            Notification.Builder(context)
        }
        return builder.setSmallIcon(android.R.drawable.stat_sys_upload)
            .setColor(Color.rgb(45, 190, 125))
            .setContentIntent(pendingIntent)
    }

    private fun createNotificationChannel(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        if (manager.getNotificationChannel(NOTIFICATION_CHANNEL_ID) == null) {
            manager.createNotificationChannel(NotificationChannel(
                NOTIFICATION_CHANNEL_ID,
                "Transfer updates",
                NotificationManager.IMPORTANCE_LOW
            ).apply { description = "Upload and download progress and completion notifications" })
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
