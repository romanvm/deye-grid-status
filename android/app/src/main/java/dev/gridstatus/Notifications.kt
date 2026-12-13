package dev.gridstatus

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat

object Notifications {
    const val CHANNEL_ALERTS = "grid_alerts"
    private const val ID_GRID = 1

    fun createChannels(context: Context) {
        val nm = context.getSystemService(NotificationManager::class.java)
        val ch = NotificationChannel(
            CHANNEL_ALERTS, "Grid alerts", NotificationManager.IMPORTANCE_HIGH
        ).apply { description = "Grid lost / grid restored" }
        nm.createNotificationChannel(ch)
    }

    /** [event] is "lost" or "restored" (from the bridge). */
    fun showGridEvent(context: Context, event: String, status: Status) {
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS)
            != PackageManager.PERMISSION_GRANTED && android.os.Build.VERSION.SDK_INT >= 33
        ) return

        val title = if (event == "lost") "🔋 Grid lost — running on battery" else "⚡ Grid restored"
        val text = buildString {
            status.batterySoc?.let { append("Battery $it%") }
            status.batteryPower?.let { if (isNotEmpty()) append(" · "); append(formatPower(it)) }
        }
        val open = PendingIntent.getActivity(
            context, 0,
            Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val n = NotificationCompat.Builder(context, CHANNEL_ALERTS)
            .setSmallIcon(R.drawable.ic_bolt)
            .setContentTitle(title)
            .setContentText(text)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_STATUS)
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        NotificationManagerCompat.from(context).notify(ID_GRID, n)
    }
}

fun formatPower(w: Int): String = when {
    w < 0 -> "charging ${-w} W"
    w > 0 -> "discharging $w W"
    else -> "idle"
}
