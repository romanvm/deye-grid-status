package dev.gridstatus

import android.Manifest
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import dev.gridstatus.widget.StatusWidget
import kotlinx.coroutines.launch
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val store = StatusStore(this)
        setContent {
            val dark = isSystemInDarkTheme()
            MaterialTheme(colorScheme = if (dark) darkColorScheme() else lightColorScheme()) {
                Surface(Modifier.fillMaxSize()) { Screen(store) }
            }
        }
    }
}

@Composable
private fun Screen(store: StatusStore) {
    val status by store.status.collectAsState(initial = Status())
    val settings by store.settings.collectAsState(initial = null)
    val scope = rememberCoroutineScope()
    val ctx = androidx.compose.ui.platform.LocalContext.current
    var message by remember { mutableStateOf("") }

    val askNotif = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    LaunchedEffect(Unit) {
        if (Build.VERSION.SDK_INT >= 33) askNotif.launch(Manifest.permission.POST_NOTIFICATIONS)
    }

    suspend fun refresh() {
        val s = settings ?: return
        if (s.baseUrl.isBlank()) { message = "Set the bridge URL below to refresh directly."; return }
        message = runCatching { StatusApi.fetch(s) }.fold(
            onSuccess = { store.save(it); StatusWidget.refresh(ctx); "" },
            onFailure = { "Bridge not reachable (${it.message}). Showing last pushed status." },
        )
    }
    LaunchedEffect(settings) { refresh() }

    Column(
        Modifier
            .fillMaxSize()
            .safeDrawingPadding()
            .verticalScroll(rememberScrollState())
            .padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        StatusCard(status)
        if (message.isNotEmpty()) Text(message, style = MaterialTheme.typography.bodySmall)
        Button(onClick = { scope.launch { refresh() } }, modifier = Modifier.fillMaxWidth()) {
            Text("Refresh")
        }
        settings?.let { SettingsBlock(it) { new -> scope.launch { store.saveSettings(new) } } }
    }
}

@Composable
private fun StatusCard(s: Status) {
    val stale = s.isStale()
    val bg = Color(if (stale) PowerState.UNKNOWN.color else s.state.color)
    Column(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(24.dp))
            .background(bg)
            .padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(s.state.emoji, fontSize = 56.sp)
        Text(s.state.title, color = Color.White, fontSize = 28.sp, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(8.dp))
        s.batterySoc?.let { Text("Battery $it%", color = Color.White, fontSize = 20.sp) }
        s.batteryPower?.let { Text(formatPower(it), color = Color.White) }
        s.gridVoltage?.let { Text("Grid %.1f V".format(it), color = Color.White) }
        Spacer(Modifier.height(8.dp))
        if (s.changedAt > 0) Text("In this state since ${fmt((s.changedAt * 1000).toLong())}", color = Color.White, fontSize = 13.sp)
        if (s.receivedAt > 0) Text("Last update ${fmt(s.receivedAt)}", color = Color.White, fontSize = 13.sp)
        if (stale) Text("⚠ No fresh data — bridge or internet may be down", color = Color.White, fontSize = 13.sp)
        if (!s.online && s.receivedAt > 0 && !stale) Text("⚠ Bridge can't reach the inverter", color = Color.White, fontSize = 13.sp)
    }
}

@Composable
private fun SettingsBlock(current: Settings, onSave: (Settings) -> Unit) {
    var url by remember(current) { mutableStateOf(current.baseUrl) }
    var token by remember(current) { mutableStateOf(current.token) }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text("Bridge", style = MaterialTheme.typography.titleMedium)
        Text(
            "Used for manual refresh (home WiFi or VPN). Alerts and widget updates come by push and work anywhere.",
            style = MaterialTheme.typography.bodySmall,
        )
        OutlinedTextField(
            value = url, onValueChange = { url = it },
            label = { Text("URL, e.g. http://192.168.1.10:8080") },
            singleLine = true, modifier = Modifier.fillMaxWidth(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
        )
        OutlinedTextField(
            value = token, onValueChange = { token = it },
            label = { Text("Token") }, singleLine = true,
            visualTransformation = PasswordVisualTransformation(),
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedButton(onClick = { onSave(Settings(url, token)) }, modifier = Modifier.fillMaxWidth()) {
            Text("Save")
        }
    }
}

private fun fmt(millis: Long): String =
    SimpleDateFormat("d MMM HH:mm", Locale.getDefault()).format(Date(millis))
