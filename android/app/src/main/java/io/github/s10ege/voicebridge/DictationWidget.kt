package io.github.s10ege.voicebridge

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.Context
import android.content.Intent
import android.widget.RemoteViews

class DictationWidget : AppWidgetProvider() {
    override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) {
        // Direct user interaction is a while-in-use exemption on Android 14+.
        // Do not put a receiver/WorkManager trampoline between the tap and service.
        val start = PendingIntent.getForegroundService(context, 3,
            Intent(context, DictationService::class.java).setAction(DictationService.ACTION_START),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        for (id in ids) {
            manager.updateAppWidget(id, RemoteViews(context.packageName, R.layout.dictation_widget).apply {
                setOnClickPendingIntent(R.id.widget_record, start)
            })
        }
    }
}
