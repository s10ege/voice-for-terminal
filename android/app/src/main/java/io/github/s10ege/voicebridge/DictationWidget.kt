package io.github.s10ege.voicebridge

import android.Manifest
import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.widget.RemoteViews

class DictationWidget : AppWidgetProvider() {
    override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) = update(context, manager, ids)

    companion object {
        fun refresh(context: Context) {
            val manager = AppWidgetManager.getInstance(context) ?: return
            update(context, manager, manager.getAppWidgetIds(ComponentName(context, DictationWidget::class.java)))
        }

        private fun update(context: Context, manager: AppWidgetManager, ids: IntArray) {
            // Direct user interaction is a while-in-use exemption on Android 14+.
            // Do not put a receiver/WorkManager trampoline between the tap and service.
            val start = if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                PendingIntent.getForegroundService(context, 3,
                    Intent(context, DictationService::class.java).setAction(DictationService.ACTION_START),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
            } else {
                PendingIntent.getActivity(context, 3, Intent(context, MainActivity::class.java),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
            }
            for (id in ids) {
                manager.updateAppWidget(id, RemoteViews(context.packageName, R.layout.dictation_widget).apply {
                    setOnClickPendingIntent(R.id.widget_record, start)
                })
            }
        }
    }
}
