package com.storelimitless.mobile

import android.app.Activity
import android.app.Dialog
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.ColorDrawable
import android.graphics.drawable.GradientDrawable
import android.view.Gravity
import android.view.Window
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView

/**
 * StoreLimitless-themed progress surface used while preparing a remote file
 * for an external app. Cancellation still interrupts the active HTTP request.
 */
internal class ExternalFilePreparingDialog(
    private val activity: Activity,
    private val onCancelled: () -> Unit
) {
    private val light = activity.getSharedPreferences(APPEARANCE_PREFERENCES, Activity.MODE_PRIVATE)
        .getString(APPEARANCE_THEME, "dark") == "light"

    private val surface = if (light) 0xFFFFFFFF.toInt() else 0xFF171D19.toInt()
    private val rowSurface = if (light) 0xFFF8FAFC.toInt() else 0xFF1D251F.toInt()
    private val border = if (light) 0xFFDCE5DE.toInt() else 0xFF2E3A32.toInt()
    private val primary = if (light) 0xFF18241D.toInt() else 0xFFF5F7F6.toInt()
    private val secondary = if (light) 0xFF52645A.toInt() else 0xFF9AA79E.toInt()
    private val accent = if (light) 0xFF15845B.toInt() else 0xFF3ECF8E.toInt()

    private val dialog = Dialog(activity)
    private var cancelDelivered = false
    private val message = TextView(activity)
    private val progress = ProgressBar(activity, null, android.R.attr.progressBarStyleHorizontal)

    init {
        val body = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(20), dp(20), dp(16))
            background = rounded(surface, border, 18)
        }

        body.addView(
            text("STORELIMITLESS  /  FILE HANDOFF", 10.5f, accent, true),
            LinearLayout.LayoutParams(-1, -2)
        )
        body.addView(
            text("Preparing file", 21f, primary, true),
            LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(8) }
        )

        message.apply {
            text = "Downloading a temporary copy…"
            textSize = 13f
            setTextColor(secondary)
            includeFontPadding = false
            setLineSpacing(dp(3).toFloat(), 1f)
        }
        body.addView(
            message,
            LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(8) }
        )

        progress.apply {
            max = 100
            isIndeterminate = true
            progressTintList = android.content.res.ColorStateList.valueOf(accent)
            progressBackgroundTintList = android.content.res.ColorStateList.valueOf(border)
        }
        body.addView(
            progress,
            LinearLayout.LayoutParams(-1, dp(5)).apply {
                topMargin = dp(18)
            }
        )

        val footer = LinearLayout(activity).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.END
        }
        footer.addView(
            TextView(activity).apply {
                text = "CANCEL"
                textSize = 12f
                typeface = Typeface.DEFAULT_BOLD
                setTextColor(accent)
                gravity = Gravity.CENTER
                setPadding(dp(18), 0, dp(18), 0)
                background = rounded(rowSurface, border, 10)
                isClickable = true
                isFocusable = true
                setOnClickListener { dialog.cancel() }
            },
            LinearLayout.LayoutParams(-2, dp(42))
        )
        body.addView(
            footer,
            LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(14) }
        )

        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE)
        dialog.setContentView(body)
        dialog.setCancelable(true)
        dialog.setCanceledOnTouchOutside(false)
        dialog.window?.setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
        dialog.setOnCancelListener {
            if (!cancelDelivered) {
                cancelDelivered = true
                onCancelled()
            }
        }
    }

    fun show() {
        if (activity.isFinishing || activity.isDestroyed) return
        dialog.show()
        dialog.window?.apply {
            val width = minOf(
                dp(420),
                (activity.resources.displayMetrics.widthPixels - dp(32)).coerceAtLeast(dp(240))
            )
            setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
            setLayout(width, WindowManager.LayoutParams.WRAP_CONTENT)
            addFlags(WindowManager.LayoutParams.FLAG_DIM_BEHIND)
            setDimAmount(0.55f)
        }
    }

    fun setMessage(value: String) {
        if (!dialog.isShowing) return
        message.text = value
        val percent = Regex("""(\d{1,3})%""").find(value)?.groupValues?.get(1)?.toIntOrNull()
        if (percent != null) {
            progress.isIndeterminate = false
            progress.progress = percent.coerceIn(0, 100)
        }
    }

    fun dismiss() {
        if (dialog.isShowing) dialog.dismiss()
    }

    val isShowing: Boolean
        get() = dialog.isShowing

    private fun text(value: String, size: Float, color: Int, bold: Boolean = false) =
        TextView(activity).apply {
            text = value
            textSize = size
            setTextColor(color)
            includeFontPadding = false
            if (bold) typeface = Typeface.DEFAULT_BOLD
            setLineSpacing(dp(2).toFloat(), 1f)
        }

    private fun rounded(fill: Int, stroke: Int, radius: Int) = GradientDrawable().apply {
        setColor(fill)
        cornerRadius = dp(radius).toFloat()
        setStroke(dp(1), stroke)
    }

    private fun dp(value: Int): Int =
        (value * activity.resources.displayMetrics.density + 0.5f).toInt()

    private companion object {
        const val APPEARANCE_PREFERENCES = "storelimitless_appearance"
        const val APPEARANCE_THEME = "theme"
    }
}
