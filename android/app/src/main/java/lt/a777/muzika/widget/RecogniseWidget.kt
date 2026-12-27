package lt.a777.muzika.widget

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.view.View
import android.widget.RemoteViews
import lt.a777.muzika.R
import lt.a777.muzika.ui.Launch
import lt.a777.muzika.ui.MainActivity

/**
 * One tap from the home screen and Muzika is listening. Nothing to refresh:
 * it is a button, with its label shown only where there is room for one.
 */
class RecogniseWidget : AppWidgetProvider() {
    override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) {
        for (id in ids) draw(context, manager, id, manager.getAppWidgetOptions(id))
    }

    override fun onAppWidgetOptionsChanged(
        context: Context, manager: AppWidgetManager, id: Int, options: Bundle,
    ) = draw(context, manager, id, options)

    private fun draw(context: Context, manager: AppWidgetManager, id: Int, options: Bundle?) {
        val width = options?.getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_WIDTH) ?: 0
        val views = RemoteViews(context.packageName, R.layout.widget_recognise)
        val wide = width >= WIDE_DP
        views.setViewVisibility(R.id.recognise_text, if (wide) View.VISIBLE else View.GONE)
        views.setInt(R.id.recognise_root, "setBackgroundResource",
            if (wide) R.drawable.widget_background else 0)
        views.setOnClickPendingIntent(R.id.recognise_root, PendingIntent.getActivity(
            context, REQUEST, intent(context),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE))
        manager.updateAppWidget(id, views)
    }

    companion object {
        private const val WIDE_DP = 150
        const val REQUEST = 40

        /** Opens Muzika listening; the tile uses it too. */
        fun intent(context: Context): Intent = Intent(context, MainActivity::class.java)
            .setAction("lt.a777.muzika.OPEN")
            .putExtra("destination", Launch.RECOGNISE)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    }
}
