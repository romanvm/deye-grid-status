package dev.gridstatus

import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import dev.gridstatus.widget.StatusWidget
import kotlinx.coroutines.runBlocking

/** Receives the bridge's data messages (topic "deye-status"). */
class GridFcmService : FirebaseMessagingService() {

    override fun onMessageReceived(message: RemoteMessage) {
        val data = message.data
        if (data["state"] == null) return
        val status = Status.fromMap(data)
        runBlocking {
            StatusStore(this@GridFcmService).save(status)
            StatusWidget.refresh(this@GridFcmService)
        }
        val event = data["grid_event"].orEmpty()
        if (event == "lost" || event == "restored") {
            Notifications.showGridEvent(this, event, status)
        }
    }

    override fun onNewToken(token: String) {
        // We use a topic, so no token needs to be registered anywhere.
        GridStatusApp.subscribeToTopic()
    }
}
