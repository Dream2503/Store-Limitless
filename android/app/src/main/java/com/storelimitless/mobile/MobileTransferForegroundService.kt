package com.storelimitless.mobile

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.os.Build
import android.os.IBinder
import android.util.Log

/** Pre-Android 14 fallback for transfers started directly by the user. */
class MobileTransferForegroundService : Service() {
    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
        startForeground(
            NOTIFICATION_ID,
            Notification.Builder(this, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.stat_sys_upload)
                .setContentTitle("StoreLimitless transfer in progress")
                .setContentText("Your upload or download is continuing in the background.")
                .setOngoing(true)
                .setCategory(Notification.CATEGORY_PROGRESS)
                .build()
        )
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
            }
            else -> {
                try {
                    EmbeddedPythonRuntime.start(applicationContext)
                } catch (error: Exception) {
                    Log.e(TAG, "Could not restore the embedded Python API", error)
                    stopSelf()
                }
            }
        }
        return START_NOT_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = getSystemService(NotificationManager::class.java) ?: return
        if (manager.getNotificationChannel(CHANNEL_ID) == null) {
            manager.createNotificationChannel(
                NotificationChannel(
                    CHANNEL_ID,
                    "File transfers",
                    NotificationManager.IMPORTANCE_LOW
                ).apply {
                    description = "Shows active StoreLimitless uploads and downloads"
                }
            )
        }
    }

    companion object {
        private const val TAG = "StoreLimitlessTransferService"
        private const val CHANNEL_ID = "storelimitless-transfer"
        private const val NOTIFICATION_ID = 44023
        const val ACTION_START = "com.storelimitless.mobile.TRANSFER_START"
        const val ACTION_STOP = "com.storelimitless.mobile.TRANSFER_STOP"
    }
}
