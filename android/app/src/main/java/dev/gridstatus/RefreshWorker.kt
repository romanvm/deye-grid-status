package dev.gridstatus

import android.content.Context
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import dev.gridstatus.widget.StatusWidget
import java.util.concurrent.TimeUnit

/**
 * Every 15 min: try /status (works on home WiFi or VPN) and redraw the widget,
 * so it greys out when pushes stop arriving.
 */
class RefreshWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val store = StatusStore(applicationContext)
        runCatching { StatusApi.fetch(store.loadSettings()) }.onSuccess { store.save(it) }
        StatusWidget.refresh(applicationContext)
        return Result.success()
    }

    companion object {
        fun schedule(context: Context) {
            val req = PeriodicWorkRequestBuilder<RefreshWorker>(15, TimeUnit.MINUTES).build()
            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                "refresh", ExistingPeriodicWorkPolicy.KEEP, req
            )
        }
    }
}
