package dev.gridstatus

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.net.HttpURLConnection
import java.net.URL

/** Fetches /status from the bridge. Works only where the bridge is reachable (home WiFi or VPN). */
object StatusApi {
    suspend fun fetch(settings: Settings): Status = withContext(Dispatchers.IO) {
        require(settings.baseUrl.isNotBlank()) { "Bridge URL is not set" }
        val conn = URL("${settings.baseUrl}/status").openConnection() as HttpURLConnection
        try {
            conn.connectTimeout = 5000
            conn.readTimeout = 5000
            if (settings.token.isNotBlank()) {
                conn.setRequestProperty("Authorization", "Bearer ${settings.token}")
            }
            val code = conn.responseCode
            if (code != 200) error("Bridge answered HTTP $code")
            Status.fromJson(conn.inputStream.bufferedReader().use { it.readText() })
        } finally {
            conn.disconnect()
        }
    }
}
