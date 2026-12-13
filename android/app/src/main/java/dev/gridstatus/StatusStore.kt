package dev.gridstatus

import android.content.Context
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.doublePreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map

private val Context.dataStore by preferencesDataStore(name = "grid_status")

data class Settings(val baseUrl: String = "", val token: String = "")

/** Last known status and the app settings, persisted with DataStore. */
class StatusStore(context: Context) {
    private val ds = context.applicationContext.dataStore

    private object K {
        val STATE = stringPreferencesKey("state")
        val CHANGED_AT = doublePreferencesKey("changed_at")
        val UPDATED_AT = doublePreferencesKey("updated_at")
        val SOC = intPreferencesKey("soc")
        val BATT = intPreferencesKey("battery_power")
        val VOLT = doublePreferencesKey("grid_voltage")
        val ONLINE = booleanPreferencesKey("online")
        val RECEIVED = longPreferencesKey("received_at")
        val URL = stringPreferencesKey("base_url")
        val TOKEN = stringPreferencesKey("token")
    }

    val status: Flow<Status> = ds.data.map { it.toStatus() }
    val settings: Flow<Settings> = ds.data.map { Settings(it[K.URL] ?: "", it[K.TOKEN] ?: "") }

    suspend fun load(): Status = status.first()
    suspend fun loadSettings(): Settings = settings.first()

    /** Saves [s] unless we already hold something newer. Returns the previous status. */
    suspend fun save(s: Status): Status {
        var previous = Status()
        ds.edit { p ->
            previous = p.toStatus()
            if (s.updatedAt != 0.0 && s.updatedAt < previous.updatedAt) return@edit
            p[K.STATE] = s.state.wire
            p[K.CHANGED_AT] = s.changedAt
            p[K.UPDATED_AT] = s.updatedAt
            s.batterySoc?.let { p[K.SOC] = it } ?: p.remove(K.SOC)
            s.batteryPower?.let { p[K.BATT] = it } ?: p.remove(K.BATT)
            s.gridVoltage?.let { p[K.VOLT] = it } ?: p.remove(K.VOLT)
            p[K.ONLINE] = s.online
            p[K.RECEIVED] = s.receivedAt
        }
        return previous
    }

    suspend fun saveSettings(s: Settings) {
        ds.edit {
            it[K.URL] = s.baseUrl.trim().trimEnd('/')
            it[K.TOKEN] = s.token.trim()
        }
    }

    private fun Preferences.toStatus() = Status(
        state = PowerState.from(this[K.STATE]),
        changedAt = this[K.CHANGED_AT] ?: 0.0,
        updatedAt = this[K.UPDATED_AT] ?: 0.0,
        batterySoc = this[K.SOC],
        batteryPower = this[K.BATT],
        gridVoltage = this[K.VOLT],
        online = this[K.ONLINE] ?: false,
        receivedAt = this[K.RECEIVED] ?: 0L,
    )
}
