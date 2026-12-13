package dev.gridstatus

import org.json.JSONObject

enum class PowerState(val wire: String, val title: String, val emoji: String, val color: Long) {
    GRID("grid", "Grid", "⚡", 0xFF2E7D32),
    GRID_CHARGING("grid_charging", "Grid · charging", "🔌", 0xFF1565C0),
    BATTERY("battery", "On battery", "🔋", 0xFFE65100),
    UNKNOWN("unknown", "No data", "❔", 0xFF616161);

    companion object {
        fun from(s: String?): PowerState = entries.firstOrNull { it.wire == s } ?: UNKNOWN
    }
}

/** Snapshot sent by the bridge (same fields over FCM and /status). Times are epoch seconds. */
data class Status(
    val state: PowerState = PowerState.UNKNOWN,
    val changedAt: Double = 0.0,
    val updatedAt: Double = 0.0,
    val batterySoc: Int? = null,
    val batteryPower: Int? = null,
    val gridVoltage: Double? = null,
    val online: Boolean = false,
    /** When the phone received this snapshot (epoch millis). */
    val receivedAt: Long = 0L,
) {
    /** True when nothing fresh has arrived for a while (bridge or internet down). */
    fun isStale(nowMillis: Long = System.currentTimeMillis()): Boolean =
        receivedAt == 0L || nowMillis - receivedAt > STALE_AFTER_MS

    companion object {
        /** Heartbeat comes every 15 min; allow two misses. */
        const val STALE_AFTER_MS = 35L * 60 * 1000

        /** From FCM data (all values are strings). */
        fun fromMap(m: Map<String, String>) = Status(
            state = PowerState.from(m["state"]),
            changedAt = m["changed_at"]?.toDoubleOrNull() ?: 0.0,
            updatedAt = m["updated_at"]?.toDoubleOrNull() ?: 0.0,
            batterySoc = m["battery_soc"]?.toIntOrNull(),
            batteryPower = m["battery_power"]?.toIntOrNull(),
            gridVoltage = m["grid_voltage"]?.toDoubleOrNull(),
            online = m["online"] == "True",
            receivedAt = System.currentTimeMillis(),
        )

        /** From the /status JSON. */
        fun fromJson(text: String): Status {
            val j = JSONObject(text)
            fun intOrNull(k: String) = if (j.isNull(k)) null else j.optInt(k)
            fun dblOrNull(k: String) = if (j.isNull(k)) null else j.optDouble(k)
            return Status(
                state = PowerState.from(j.optString("state")),
                changedAt = j.optDouble("changed_at", 0.0),
                updatedAt = j.optDouble("updated_at", 0.0),
                batterySoc = intOrNull("battery_soc"),
                batteryPower = intOrNull("battery_power"),
                gridVoltage = dblOrNull("grid_voltage"),
                online = j.optBoolean("online", false),
                receivedAt = System.currentTimeMillis(),
            )
        }
    }
}
