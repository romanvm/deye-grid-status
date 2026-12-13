package dev.gridstatus.widget

import android.content.Context
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.glance.GlanceId
import androidx.glance.GlanceModifier
import androidx.glance.action.actionStartActivity
import androidx.glance.action.clickable
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.GlanceAppWidgetReceiver
import androidx.glance.appwidget.cornerRadius
import androidx.glance.appwidget.provideContent
import androidx.glance.appwidget.updateAll
import androidx.glance.background
import androidx.glance.layout.Alignment
import androidx.glance.layout.Column
import androidx.glance.layout.fillMaxSize
import androidx.glance.layout.padding
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextStyle
import androidx.glance.unit.ColorProvider
import dev.gridstatus.MainActivity
import dev.gridstatus.PowerState
import dev.gridstatus.Status
import dev.gridstatus.StatusStore
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class StatusWidget : GlanceAppWidget() {

    override suspend fun provideGlance(context: Context, id: GlanceId) {
        val status = StatusStore(context).load()
        provideContent { Content(status) }
    }

    @Composable
    private fun Content(s: Status) {
        val stale = s.isStale()
        val bg = if (stale) Color(PowerState.UNKNOWN.color) else Color(s.state.color)
        val white = ColorProvider(Color.White)
        Column(
            modifier = GlanceModifier
                .fillMaxSize()
                .background(bg)
                .cornerRadius(16.dp)
                .padding(10.dp)
                .clickable(actionStartActivity<MainActivity>()),
            verticalAlignment = Alignment.CenterVertically,
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Text(s.state.emoji, style = TextStyle(fontSize = 26.sp))
            Text(
                s.state.title,
                style = TextStyle(color = white, fontSize = 15.sp, fontWeight = FontWeight.Bold),
            )
            s.batterySoc?.let {
                Text("Battery $it%", style = TextStyle(color = white, fontSize = 13.sp))
            }
            val sub = when {
                stale && s.receivedAt != 0L -> "no update since ${hhmm(s.receivedAt)}"
                s.changedAt > 0 -> "since ${hhmm((s.changedAt * 1000).toLong())}"
                else -> ""
            }
            if (sub.isNotEmpty()) Text(sub, style = TextStyle(color = white, fontSize = 11.sp))
        }
    }

    private fun hhmm(millis: Long): String {
        val oneDay = 24L * 3600 * 1000
        val pattern = if (System.currentTimeMillis() - millis > oneDay) "d MMM HH:mm" else "HH:mm"
        return SimpleDateFormat(pattern, Locale.getDefault()).format(Date(millis))
    }

    companion object {
        suspend fun refresh(context: Context) = StatusWidget().updateAll(context)
    }
}

class StatusWidgetReceiver : GlanceAppWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = StatusWidget()
}
