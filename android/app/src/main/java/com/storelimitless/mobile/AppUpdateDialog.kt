package com.storelimitless.mobile

import android.app.Activity
import android.app.Dialog
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.ColorDrawable
import android.graphics.drawable.GradientDrawable
import android.view.Gravity
import android.view.View
import android.view.Window
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import java.util.Locale

/** The updater uses the same green accent and light/dark surfaces as the app. */
internal class AppUpdateDialog(private val activity: Activity, light: Boolean) {
    private val surface = if (light) 0xFFFFFFFF.toInt() else 0xFF171D19.toInt()
    private val border = if (light) 0xFFDCE5DE.toInt() else 0xFF2E3A32.toInt()
    private val dialogTextColor = if (light) 0xFF18241D.toInt() else 0xFFF5F7F6.toInt()
    private val muted = if (light) 0xFF52645A.toInt() else 0xFF9AA79E.toInt()
    private val accent = if (light) 0xFF15845B.toInt() else 0xFF3ECF8E.toInt()
    private val dialog = Dialog(activity)
    private val body = LinearLayout(activity).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(22), dp(22), dp(22), dp(18))
        background = rounded(surface, border, 16)
    }
    private val eyebrow = text("STORELIMITLESS  •  APP UPDATE", 11f, accent, true)
    private val title = text("Update available", 22f, dialogTextColor, true)
    private val detail = text("", 14f, muted)
    private val status = text("", 13f, dialogTextColor, true)
    private val bar = ProgressBar(activity, null, android.R.attr.progressBarStyleHorizontal).apply {
        max = 100
        isIndeterminate = true
        progressTintList = ColorStateList.valueOf(accent)
        indeterminateTintList = ColorStateList.valueOf(accent)
        progressBackgroundTintList = ColorStateList.valueOf(border)
    }
    private val bytes = text("", 12f, muted)
    private val actions = LinearLayout(activity).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.END
        visibility = View.GONE
    }

    init {
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE)
        dialog.setCancelable(false)
        dialog.setCanceledOnTouchOutside(false)
        add(eyebrow, 0)
        add(title, 8)
        add(detail, 8)
        add(status, 20)
        body.addView(bar, LinearLayout.LayoutParams(-1, dp(10)).apply { topMargin = dp(10) })
        add(bytes, 8)
        add(actions, 18)
        val scroll = ScrollView(activity).apply {
            isFillViewport = true
            addView(body)
        }
        dialog.setContentView(scroll)
        dialog.window?.setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
    }

    fun show() {
        dialog.show()
        dialog.window?.apply {
            val width = minOf(dp(420), (activity.resources.displayMetrics.widthPixels - dp(32)).coerceAtLeast(dp(200)))
            setLayout(width, WindowManager.LayoutParams.WRAP_CONTENT)
            addFlags(WindowManager.LayoutParams.FLAG_DIM_BEHIND)
            setDimAmount(0.55f)
        }
    }

    fun dismiss() = dialog.dismiss()

    fun progress(value: UpdateProgress) {
        title.text = "Updating StoreLimitless"
        detail.text = "A newer app release is available. Keep StoreLimitless open while the update downloads."
        status.text = if (value.percent >= 0 && value.stage == "Downloading update") "${value.stage}  ·  ${value.percent}%" else value.stage
        bar.visibility = View.VISIBLE
        bar.isIndeterminate = value.percent < 0 || value.stage == "Verifying update"
        if (!bar.isIndeterminate) bar.progress = value.percent.coerceIn(0, 100)
        bytes.text = if (value.totalBytes > 0) "${size(value.downloadedBytes)} / ${size(value.totalBytes)}"
            else if (value.downloadedBytes > 0) size(value.downloadedBytes) else ""
        bytes.visibility = if (bytes.text.isEmpty()) View.GONE else View.VISIBLE
        actions.visibility = View.GONE
    }

    fun ready(update: AppUpdate, uploadedAt: String, onInstall: () -> Unit, onLater: () -> Unit) {
        title.text = "Ready to install"
        detail.text = "Version ${update.versionName}  ·  Build ${update.versionCode}\nReleased $uploadedAt"
        status.text = "Download complete · Verified"
        bar.isIndeterminate = false
        bar.progress = 100
        bytes.text = "Android will ask you to confirm installation."
        bytes.visibility = View.VISIBLE
        actions.removeAllViews()
        actions.addView(button("Later", false, onLater), LinearLayout.LayoutParams(0, dp(44), 1f).apply { marginEnd = dp(10) })
        actions.addView(button("Install update", true, onInstall), LinearLayout.LayoutParams(0, dp(44), 1.35f))
        actions.visibility = View.VISIBLE
    }

    private fun add(view: View, top: Int) {
        body.addView(view, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(top) })
    }

    private fun button(label: String, primary: Boolean, action: () -> Unit): Button =
        Button(activity).apply {
            text = label
            isAllCaps = false
            textSize = 13f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(if (primary) Color.WHITE else dialogTextColor)
            background = rounded(if (primary) 0xFF16804F.toInt() else surface, if (primary) 0xFF16804F.toInt() else border, 9)
            setPadding(dp(8), 0, dp(8), 0)
            minimumHeight = 0
            minHeight = 0
            setOnClickListener { action() }
        }

    private fun text(value: String, size: Float, color: Int, bold: Boolean = false): TextView =
        TextView(activity).apply {
            text = value
            textSize = size
            setTextColor(color)
            if (bold) typeface = Typeface.DEFAULT_BOLD
            setLineSpacing(dp(3).toFloat(), 1f)
        }

    private fun rounded(fill: Int, stroke: Int, radius: Int) = GradientDrawable().apply {
        setColor(fill)
        cornerRadius = dp(radius).toFloat()
        setStroke(dp(1), stroke)
    }

    private fun size(bytes: Long): String = String.format(Locale.getDefault(), "%.1f MiB", bytes.coerceAtLeast(0L) / 1048576.0)
    private fun dp(value: Int): Int = (value * activity.resources.displayMetrics.density + 0.5f).toInt()
}
