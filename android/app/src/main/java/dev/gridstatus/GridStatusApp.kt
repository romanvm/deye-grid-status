package dev.gridstatus

import android.app.Application
import android.util.Log
import com.google.firebase.messaging.FirebaseMessaging

class GridStatusApp : Application() {
    override fun onCreate() {
        super.onCreate()
        Notifications.createChannels(this)
        subscribeToTopic()
        RefreshWorker.schedule(this)
    }

    companion object {
        /** Must match [fcm] topic in the bridge config. */
        const val TOPIC = "deye-status"

        fun subscribeToTopic() {
            FirebaseMessaging.getInstance().subscribeToTopic(TOPIC)
                .addOnCompleteListener { Log.i("GridStatus", "Topic subscribe ok=${it.isSuccessful}") }
        }
    }
}
