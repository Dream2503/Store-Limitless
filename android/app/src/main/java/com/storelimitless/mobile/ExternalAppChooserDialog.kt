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
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.view.View
import android.content.pm.ResolveInfo
import android.text.TextUtils

/**
 * StoreLimitless-styled replacement for Android's system "Open with" resolver.
 * The operating system still launches the chosen app; only the chooser surface
 * is rendered by StoreLimitless so it follows the user's saved appearance mode.
 */
internal class ExternalAppChooserDialog(
    private val activity: Activity,
    private val filename: String,
    private val apps: List<ResolveInfo>,
    private val onSelected: (ResolveInfo) -> Unit,
    private val onCancelled: () -> Unit
) {
    private val light = activity.getSharedPreferences(APPEARANCE_PREFERENCES, Activity.MODE_PRIVATE)
        .getString(APPEARANCE_THEME, "dark") == "light"

    private val surface = if (light) 0xFFFFFFFF.toInt() else 0xFF171D19.toInt()
    private val rowSurface = if (light) 0xFFF8FAFC.toInt() else 0xFF1D251F.toInt()
    private val border = if (light) 0xFFDCE5DE.toInt() else 0xFF2E3A32.toInt()
    private val dialogTextColor = if (light) 0xFF18241D.toInt() else 0xFFF5F7F6.toInt()
    private val muted = if (light) 0xFF52645A.toInt() else 0xFF9AA79E.toInt()
    private val accent = if (light) 0xFF15845B.toInt() else 0xFF3ECF8E.toInt()

    private val dialog = Dialog(activity)
    private var completed = false

    private val body = LinearLayout(activity).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(20), dp(20), dp(20), dp(16))
        background = rounded(surface, border, 18)
    }

    init {
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE)
        dialog.setCancelable(true)
        dialog.setCanceledOnTouchOutside(true)

        body.addView(
            text("STORELIMITLESS  /  EXTERNAL APP", 10.5f, accent, true),
            LinearLayout.LayoutParams(-1, -2)
        )
        body.addView(
            text("Open with", 22f, dialogTextColor, true),
            LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(7) }
        )
        body.addView(
            text("Choose an app to open " + filename, 13f, muted).apply {
                maxLines = 2
                ellipsize = TextUtils.TruncateAt.END
            },
            LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(5) }
        )

        body.addView(
            View(activity).apply { setBackgroundColor(border) },
            LinearLayout.LayoutParams(-1, dp(1)).apply {
                topMargin = dp(16)
                bottomMargin = dp(12)
            }
        )

        val appRows = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
        }
        apps.forEachIndexed { index, app ->
            appRows.addView(
                appRow(app),
                LinearLayout.LayoutParams(-1, dp(64)).apply {
                    if (index > 0) topMargin = dp(7)
                }
            )
        }

        val scrollHeight = minOf(dp((apps.size * 71).coerceAtLeast(64)), dp(360))
        body.addView(
            ScrollView(activity).apply {
                isFillViewport = true
                isVerticalScrollBarEnabled = false
                addView(appRows, android.widget.FrameLayout.LayoutParams(-1, -2))
            },
            LinearLayout.LayoutParams(-1, scrollHeight)
        )

        val footer = LinearLayout(activity).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.END
        }
        footer.addView(
            TextView(activity).apply {
                text = "Cancel"
                textSize = 13f
                typeface = Typeface.DEFAULT_BOLD
                setTextColor(dialogTextColor)
                gravity = Gravity.CENTER
                setPadding(dp(20), 0, dp(20), 0)
                background = rounded(rowSurface, border, 10)
                isClickable = true
                isFocusable = true
                setOnClickListener { cancel() }
            },
            LinearLayout.LayoutParams(-2, dp(42))
        )
        body.addView(
            footer,
            LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(14) }
        )

        dialog.setContentView(body)
        dialog.window?.setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
        dialog.setOnCancelListener {
            if (!completed) {
                completed = true
                onCancelled()
            }
        }
    }

    fun show() {
        if (activity.isFinishing || activity.isDestroyed) {
            cancel()
            return
        }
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

    private fun appRow(app: ResolveInfo): LinearLayout {
        val packageManager = activity.packageManager
        val label = runCatching { app.loadLabel(packageManager).toString() }
            .getOrDefault(app.activityInfo.packageName)
            .ifBlank { app.activityInfo.packageName }
        val icon = runCatching { app.loadIcon(packageManager) }.getOrNull()
            ?: packageManager.defaultActivityIcon

        val row = LinearLayout(activity).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(10), dp(8), dp(12), dp(8))
            background = rounded(rowSurface, border, 12)
            isClickable = true
            isFocusable = true
        }

        row.addView(
            ImageView(activity).apply {
                setImageDrawable(icon)
                scaleType = ImageView.ScaleType.FIT_CENTER
                setPadding(dp(5), dp(5), dp(5), dp(5))
                background = rounded(surface, border, 9)
                contentDescription = label
            },
            LinearLayout.LayoutParams(dp(46), dp(46))
        )
        row.addView(
            text(label, 14f, dialogTextColor, true).apply {
                maxLines = 1
                ellipsize = TextUtils.TruncateAt.END
            },
            LinearLayout.LayoutParams(0, -2, 1f).apply { marginStart = dp(12) }
        )
        row.addView(
            TextView(activity).apply {
                text = "›"
                textSize = 25f
                setTextColor(accent)
                gravity = Gravity.CENTER
            },
            LinearLayout.LayoutParams(dp(24), -1)
        )
        row.setOnClickListener {
            if (completed) return@setOnClickListener
            completed = true
            dialog.dismiss()
            onSelected(app)
        }
        return row
    }

    private fun cancel() {
        if (completed) return
        completed = true
        dialog.dismiss()
        onCancelled()
    }

    private fun text(value: String, size: Float, color: Int, bold: Boolean = false): TextView =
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
