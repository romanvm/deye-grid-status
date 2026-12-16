# CLAUDE.md

Phone alerts and a home-screen widget for a single-phase Deye hybrid inverter
with a Solarman WiFi logger and a battery. The project only tracks grid and battery
state, so PV (solar) registers are not used.

## Architecture

```
inverter ──Solarman V5 over tcp/8899──> bridge (Python, home server) ──FCM topic push──> Android app + widget
                                             └── GET /status (JSON, LAN/VPN only)
```

- **deye-bridge/** is a Python service that runs 24/7 on a home Linux server under systemd
  (it can be a small single-board computer, including 32-bit ARM).
  It polls the logger, works out the state, debounces it, pushes changes to Firebase Cloud
  Messaging and serves `/status`.
- **android/** is a Kotlin app. It has a Compose status screen, a Jetpack Glance widget, an FCM receiver and
  notifications, plus a WorkManager job that refreshes every 15 minutes.
- The phone never talks to the inverter directly. Push messages are the main channel, so the app
  works on mobile data. `/status` is only used for manual refresh when the phone is on home WiFi or VPN.

## Layout

```
deye-bridge/
  deye_bridge.py        single-file service (config, inverter reading, StateTracker, FcmSender, HTTP)
  test_bridge.py        unittest suite (no network, no hardware)
  .env.example          all settings, DEYE_* variables
  deye-bridge.service   user-level systemd unit (paths assume a clone in ~/deye-grid-status)
  requirements.txt      pysolarmanv5, google-auth, requests, python-dotenv
android/
  app/src/main/java/dev/gridstatus/
    Model.kt            PowerState enum, Status data class, parsing from FCM map / JSON
    StatusStore.kt      DataStore: last status + settings (bridge URL, token)
    StatusApi.kt        GET /status with HttpURLConnection
    GridFcmService.kt   onMessageReceived -> save, refresh widget, notify on grid_event
    GridStatusApp.kt    channels, topic subscribe, schedules RefreshWorker
    RefreshWorker.kt    15-minute periodic fetch + widget redraw (staleness)
    Notifications.kt    "grid_alerts" channel, notification builder
    MainActivity.kt     Compose UI and settings
    widget/StatusWidget.kt  Glance widget + receiver
README.md               human setup guide (Firebase, server install, app build)
```

## Commands

```bash
# Bridge (deps are needed even for the tests; venv in the repo root .venv, gitignored)
uv venv --python 3.12 && uv pip install -r deye-bridge/requirements.txt   # once, from repo root
cd deye-bridge && uv run python -m unittest -v test_bridge.py
cd deye-bridge && uv run python deye_bridge.py --env-file .env -v   # run locally (needs DEYE_LOGGER_IP/SERIAL)

# Android (needs app/google-services.json from the Firebase console)
# Gradle runs on JDK 17 via android/gradle/gradle-daemon-jvm.properties; JAVA_HOME is not needed
# (the default java may be 25, which Gradle 8.14 can't build on).
make build-android-app                         # = cd android && ./gradlew assembleRelease
cd android && ./gradlew assembleDebug
cd android && ./gradlew assembleRelease        # signed with the debug key on purpose (personal use)
```

Run the bridge tests after every bridge change, and build the app after every app change.

## The contract between bridge and app (keep both sides in sync)

The FCM data message and the `/status` JSON carry the same fields as `Snapshot` in
`deye_bridge.py`:

| field | notes |
|---|---|
| `state` | `grid` / `grid_charging` / `battery` / `unknown`; maps to `PowerState.wire` |
| `previous_state` | same values |
| `changed_at`, `updated_at` | epoch **seconds**, float |
| `battery_soc`, `battery_power`, `grid_voltage`, `grid_relay`, `running_state` | may be null/empty |
| `online` | bool; in FCM it is the string `"True"` / `"False"` (Python `str()`) |
| `event` | FCM only: `change` or `heartbeat` |
| `grid_event` | FCM only: `lost`, `restored` or empty. **The app notifies only on this field.** |

- FCM data values are always strings; `FcmSender.send()` converts them, and `None` becomes `""`.
- The topic name `deye-status` appears in `.env` (`DEYE_FCM_TOPIC`) and in `GridStatusApp.TOPIC`.
- When you add a field, update `Snapshot`, `Status.fromMap`, `Status.fromJson`, `StatusStore`
  and the tests.

## Inverter registers (holding registers, single-phase Deye hybrid)

| reg | meaning | verified |
|---|---|---|
| 59 | running state (2 = normal) | yes |
| 150 | grid voltage ×0.1 V | yes (2133 = 213.3 V) |
| 184 | battery SOC % | yes |
| 190 | battery power W, signed int16, negative = charging | yes (-2078) |
| 194 | grid relay, 1 = connected | 1 verified; the 0 value on grid loss is not yet confirmed |

Registers 150–194 are read in one request, plus 59 separately. Keep requests few: the
Solarman logger is slow and sometimes drops connections, and `Inverter.read()` reconnects
on the next poll. To check any new register, read it on the real hardware first,
for example with `deye-read` from the deye-controller package. Don't guess register addresses.

## State logic (`classify` + `StateTracker`)

- The grid counts as lost if relay != 1 **or** voltage < `DEYE_MIN_GRID_VOLTAGE` (150).
- Charging: battery power <= -`DEYE_CHARGE_THRESHOLD_WATTS` (50).
- Debounce: a grid on/off change must last 10 s; charging on/off must last 60 s.
- The first reading after start commits immediately (UNKNOWN -> X) and never notifies.
- If the logger doesn't answer for 90 s, the state becomes `unknown` and `online=false`.
- Grid alerts are pushed with HIGH priority and retried for up to 2 h, because the
  internet may be down during an outage. Heartbeats are NORMAL priority, sent once on a
  best-effort basis.

## Constraints and conventions

- **Bridge runtime:** Python **3.12+** in a uv venv on a home Linux server, which may be a 32-bit
  ARM board (`uv venv --python 3.12` downloads CPython 3.12, armv7 included, if it isn't installed). Write
  idiomatic 3.12: `X | None` and builtin generics, `type` aliases, `StrEnum` (`State`),
  `typing.Self`, `@dataclass(slots=True)` (frozen for value types), no `from __future__ import
  annotations` and no `typing.Optional`/`List`/`Dict`. `Config.from_env` converts values with
  each field's runtime type (`f.type`), so field annotations must be real classes. Don't add
  dependencies that need compiled wheels (no
  grpc / firebase-admin; FCM goes through the HTTP v1 API with `google-auth` + `requests`).
  Prefer the standard library.
- **Bridge config:** only `DEYE_*` environment variables, loaded from `.env` by python-dotenv's
  `load_dotenv()`, with real environment variables taking precedence. New settings go in the `Config`
  dataclass with a default; `Config.from_env` picks them up automatically by field name
  (`foo_bar` -> `DEYE_FOO_BAR`). Document each one in `.env.example`.
- The bridge stays a single file unless it grows a lot. Logging uses the `logging` module, and
  systemd/journald adds timestamps.
- **Android:** Kotlin, minSdk 26, target/compileSdk 35, Compose + Material 3, Glance 1.1,
  DataStore, WorkManager, Firebase Messaging via the BoM. No DI framework and no network library,
  to keep it small. Package / applicationId `dev.gridstatus`.
- The widget has no `updatePeriodMillis`. It is redrawn by `StatusWidget.refresh()` from the FCM
  service, the RefreshWorker and the activity.
- `usesCleartextTraffic="true"` is intentional, because the bridge is plain HTTP on the LAN or VPN.

## Never commit / never print

- `android/app/google-services.json`
- `deye-bridge/.env`, `service-account.json` (Firebase admin key)
- The `DEYE_HTTP_TOKEN` value

These are listed in the `.gitignore` files.

## Deployment (home Linux server)

The bridge runs from a sparse Git clone (`deye-bridge/` only) in `~/deye-grid-status` as the
server user's own **user-level** systemd service (`~/.config/systemd/user/deye-bridge.service`,
`loginctl enable-linger` so it runs at boot without a login). The venv is `.venv` in the clone root,
managed with `uv`; `.env` and `service-account.json` sit in the clone's `deye-bridge/` (gitignored).
The unit runs `.venv/bin/python` directly, so it doesn't need `uv` at runtime. After changing the
bridge: `git pull`, `uv pip install -r deye-bridge/requirements.txt` (a new dependency missing
there stops the service from starting), then `systemctl --user restart deye-bridge` and
`journalctl --user -u deye-bridge -f`. If the unit file changed, copy it again and run
`systemctl --user daemon-reload`. The README has the same steps under "Updating the bridge". The server and the internet router should stay powered during
a grid outage (for example from the inverter's backup output or a UPS); otherwise the bridge
can't report the outage it is meant to detect.

## Ideas not done yet

- An alert when SOC drops below a threshold while on battery
- Estimated time left on battery (SOC × capacity / load); the load power register is not verified yet
- A history log on the bridge (SQLite) and a simple chart in the app
- Confirming register 194 = 0 during a real grid loss
