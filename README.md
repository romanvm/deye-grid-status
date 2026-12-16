# Deye Grid Status

Phone alerts and a home-screen widget for a single-phase Deye hybrid inverter
with a Solarman WiFi logger and a battery.

```
inverter ──WiFi logger :8899──> bridge on home server ──FCM push──> Android app + widget
                                     └── /status (JSON, LAN/VPN)
```

States: **Grid** · **Grid + charging** · **On battery** · **No data**.
Notifications fire only on *Grid lost* / *Grid restored*.

---

## 1. Firebase project (one time, ~5 min)

1. Go to https://console.firebase.google.com → **Add project** (Analytics not needed).
2. **Add app → Android**, package name `dev.gridstatus`.
   Download **google-services.json** and put it in `android/app/`.
3. **Project settings → Service accounts → Generate new private key**.
   This JSON file is for the bridge (step 2). Keep it secret.

## 2. Bridge on a home Linux server

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin deye-bridge
sudo mkdir -p /opt/deye-bridge
sudo cp deye-bridge/deye_bridge.py deye-bridge/requirements.txt /opt/deye-bridge/
sudo cp deye-bridge/.env.example /opt/deye-bridge/.env
sudo cp ~/Downloads/<your-project>-firebase-adminsdk-xxxx.json /opt/deye-bridge/service-account.json

sudo python3 -m venv /opt/deye-bridge/venv
sudo /opt/deye-bridge/venv/bin/pip install -r /opt/deye-bridge/requirements.txt

sudo nano /opt/deye-bridge/.env          # set DEYE_LOGGER_IP, DEYE_LOGGER_SERIAL, DEYE_HTTP_TOKEN
sudo chown -R root:deye-bridge /opt/deye-bridge
sudo chmod 640 /opt/deye-bridge/.env /opt/deye-bridge/service-account.json
```

Try it in the foreground first:

```bash
sudo -u deye-bridge /opt/deye-bridge/venv/bin/python /opt/deye-bridge/deye_bridge.py \
     --env-file /opt/deye-bridge/.env -v
curl -H "Authorization: Bearer <token>" http://localhost:8080/status
```

Then install it as a service:

```bash
sudo cp deye-bridge/deye-bridge.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now deye-bridge
journalctl -u deye-bridge -f
```

All settings live in `.env` (see `.env.example` for the full list). Only
`DEYE_LOGGER_IP` and `DEYE_LOGGER_SERIAL` are required. Without a service
account file, set `DEYE_FCM_ENABLED=false` to run with `/status` only.
After editing `.env`: `sudo systemctl restart deye-bridge`.

### Updating the bridge

Copy both the script and `requirements.txt`, and reinstall the dependencies
before restarting. New releases can add packages (for example `python-dotenv`),
and the service won't start if one is missing.

```bash
sudo cp deye-bridge/deye_bridge.py deye-bridge/requirements.txt /opt/deye-bridge/
sudo /opt/deye-bridge/venv/bin/pip install -r /opt/deye-bridge/requirements.txt
sudo systemctl restart deye-bridge
journalctl -u deye-bridge -f
```

Tests need the dependencies from `requirements.txt` installed. For local
development, use a venv in the repository root:

```bash
# from the repository root
python3 -m venv .venv && .venv/bin/python -m pip install -r deye-bridge/requirements.txt
cd deye-bridge && ../.venv/bin/python -m unittest test_bridge.py
```

## 3. Android app

### Build requirements

- **JDK 17 installed** (for example `sudo apt install openjdk-17-jdk`). It doesn't
  have to be your default `java`, and you don't need to set `JAVA_HOME`:
  `android/gradle/gradle-daemon-jvm.properties` makes Gradle find JDK 17 on its own
  and run the build on it. This matters because the Gradle wrapper (8.14.3) can't
  run builds on Java 25 or newer.
- **Android SDK** with **Platform 35** (`compileSdk = 35`) and **Build-Tools 35**.
  Android Studio installs these into `~/Android/Sdk`. Without Studio:
  1. Download the "Command line tools only" zip from
     https://developer.android.com/studio and unzip it so the files end up in
     `~/Android/Sdk/cmdline-tools/latest/` (the `latest` folder name is required).
  2. Add `~/Android/Sdk/cmdline-tools/latest/bin` to your `PATH` and install the
     packages:
     ```bash
     android sdk install build-tools/35.0.0 platforms/android-35 platform-tools
     ```
     `platform-tools` provides `adb`. You only need it to install the APK or read
     logs over USB, not to build.
     Older command-line tools don't include `android`. With those, use
     `sdkmanager --licenses` and then
     `sdkmanager "platforms;android-35" "build-tools;35.0.0" "platform-tools"`.
  3. Set `ANDROID_HOME=~/Android/Sdk`, or put `sdk.dir=/path/to/Android/Sdk` in
     `android/local.properties`.
- **`android/app/google-services.json`** from step 1. The build fails without it.
- **Internet access on the first build.** The wrapper downloads Gradle and all
  dependencies. You don't need to install Gradle or Kotlin yourself.

### Build and install

1. Make sure your `google-services.json` is in `android/app/`.
2. Open the `android/` folder in Android Studio and let Gradle sync.
3. **Run** on your phone, or **Build → Build APK(s)**.
   CLI: `make build-android-app` from the repository root (or `./gradlew assembleRelease`
   in `android/`) → `android/app/build/outputs/apk/release/app-release.apk`
   (signed with the debug key, fine for personal installs).
4. Allow notifications when asked.
5. Long-press the home screen → Widgets → **Grid Status**.
6. Optional: in the app, enter the bridge URL (`http://<server-ip>:8080`, or
   its VPN address) and the token, for the manual **Refresh** button.

Alerts and widget updates arrive by push, so they work on mobile data or any
WiFi. The URL is used only for manual refresh and the 15-minute background
check.

## How it behaves

| Situation | What you see |
|---|---|
| Grid lost for ≥ 10 s | High-priority notification, widget turns orange |
| Grid back for ≥ 10 s | Notification, widget turns green/blue |
| Charging starts/stops for ≥ 60 s | Widget updates silently |
| Every 15 min | Silent heartbeat refreshes SOC on the widget |
| No push for 35 min | Widget greys out: "no update since HH:MM" |
| Logger silent for 90 s | State "No data" (bridge can't reach the inverter) |
| Bridge's internet down | Grid alerts are retried for up to 2 h |

## Registers used (single-phase Deye hybrid)

| Register | Meaning |
|---|---|
| 59 | running state |
| 150 | grid voltage ×0.1 V |
| 184 | battery SOC % |
| 190 | battery power W, signed, negative = charging |
| 194 | grid relay, 1 = connected |

Check once by switching off the grid breaker: register 194 should go to 0,
and the grid voltage should drop. The bridge treats the grid as lost if the
relay isn't 1 **or** the voltage is below `DEYE_MIN_GRID_VOLTAGE`.

## Battery saving on some phones

Xiaomi, Samsung and Huawei can delay pushes to apps they consider unused.
If alerts arrive late, set Grid Status to **Unrestricted** battery usage
(and allow autostart on Xiaomi).
