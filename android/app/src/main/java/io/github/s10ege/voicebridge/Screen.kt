package io.github.s10ege.voicebridge

import android.app.Activity
import android.os.Build
import android.view.WindowInsets
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

internal fun Activity.screen(): LinearLayout {
    val padding = (24 * resources.displayMetrics.density).toInt()
    val page = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(padding, padding, padding, padding)
    }
    val scroll = ScrollView(this).apply {
        isFillViewport = true
        addView(page)
        setOnApplyWindowInsetsListener { view, insets ->
            if (Build.VERSION.SDK_INT >= 30) {
                val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
                view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            } else {
                @Suppress("DEPRECATION")
                view.setPadding(insets.systemWindowInsetLeft, insets.systemWindowInsetTop,
                    insets.systemWindowInsetRight, insets.systemWindowInsetBottom)
            }
            insets
        }
    }
    setContentView(scroll)
    return page
}

internal fun LinearLayout.label(stringId: Int, size: Float = 16f): TextView =
    TextView(context).apply {
        setText(stringId)
        textSize = size
        val gap = (8 * resources.displayMetrics.density).toInt()
        setPadding(0, gap, 0, gap)
        this@label.addView(this)
    }

internal fun LinearLayout.button(stringId: Int, action: () -> Unit): Button =
    Button(context).apply {
        setText(stringId)
        setOnClickListener { action() }
        this@button.addView(this, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT))
    }
