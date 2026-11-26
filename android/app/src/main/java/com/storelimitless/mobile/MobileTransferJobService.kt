package com.storelimitless.mobile

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.job.JobParameters
import android.app.job.JobService
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log

/**
 * API 34+ user-initiated data transfer job. It keeps the app process eligible to
 * run while the WebView-submitted upload/import request finishes on the local API.
 */
class MobileTransferJobService : JobService() {
    private val handler = Handler(Looper.getMainLooper())
    private var currentParams: JobParameters? = null
    private val completionCheck = object : Runnable {
        override fun run() {
            val params = currentParams ?: return
            if (!MobileTransferScheduler.hasActiveTransfers(this@MobileTransferJobService)) {
                currentParams = null
                jobFinished(params, false)
                return
            }
            handler.postDelayed(this, 1_000L)
        }
    }

    override fun onStartJob(params: JobParameters): Boolean {
        currentParams = params
        createNotificationChannel()
        val notification = Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.stat_sys_upload)
            .setContentTitle("StoreLimitless transfer in progress")
            .setContentText("Your upload or download is continuing in the background.")
            .setOngoing(true)
            .setCategory(Notification.CATEGORY_PROGRESS)
            .build()

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            setNotification(
                params,
                NOTIFICATION_ID,
                notification,
                JobService.JOB_END_NOTIFICATION_POLICY_REMOVE
            )
        }

        Thread({
            try {
                // Remote transfers already run on the selected hosted backend.
                if (!BackendSelection.wasRemote(applicationContext)) {
                    EmbeddedPythonRuntime.start(applicationContext)
                }
            } catch (error: Exception) {
                Log.e(TAG, "Could not restore the local StoreLimitless servers for a transfer", error)
                handler.post {
                    currentParams?.let { activeParams ->
                        currentParams = null
                        jobFinished(activeParams, true)
                    }
                }
            }
        }, "storelimitless-background-runtime").start()

        handler.removeCallbacks(completionCheck)
        handler.post(completionCheck)
        return true
    }

    override fun onStopJob(params: JobParameters): Boolean {
        handler.removeCallbacks(completionCheck)
        currentParams = null
        // Re-schedule if Android stops the job while an upload is still active.
        return MobileTransferScheduler.hasActiveTransfers(applicationContext)
    }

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
        private const val TAG = "StoreLimitlessTransferJob"
        private const val CHANNEL_ID = "storelimitless-transfer"
        private const val NOTIFICATION_ID = 44022
    }
}
