#!/usr/bin/env python3
"""
Deye inverter -> phone bridge.

Polls a Deye hybrid inverter through its Solarman WiFi logger (tcp/8899),
works out the power state, and pushes changes to the phone through
Firebase Cloud Messaging. Also serves the current state as JSON on /status.

States:
    grid           - grid connected, battery not charging
    grid_charging  - grid connected, battery charging
    battery        - grid lost, running from the battery
    unknown        - the logger has not answered for a while
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import signal
import threading
import time
from dataclasses import asdict, dataclass, fields
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

import requests
from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from pysolarmanv5 import PySolarmanV5

log = logging.getLogger("deye-bridge")

GRID = "grid"
GRID_CHARGING = "grid_charging"
BATTERY = "battery"
UNKNOWN = "unknown"
ON_GRID_STATES = (GRID, GRID_CHARGING)

# Holding registers (single-phase Deye hybrid inverter)
REG_RUNNING_STATE = 59
REG_BLOCK_START = 150          # read 150..194 in one request
REG_GRID_VOLTAGE = 150         # x0.1 V
REG_BATTERY_SOC = 184          # %
REG_BATTERY_POWER = 190        # W, signed, negative = charging
REG_GRID_RELAY = 194           # 1 = connected to the grid
REG_BLOCK_LEN = REG_GRID_RELAY - REG_BLOCK_START + 1


def to_signed16(v: int) -> int:
    return v - 0x10000 if v >= 0x8000 else v


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

@dataclass
class Config:
    logger_ip: str
    logger_serial: int
    logger_port: int = 8899
    modbus_slave_id: int = 1
    poll_seconds: float = 5.0
    offline_after_seconds: float = 90.0
    min_grid_voltage: float = 150.0
    charge_threshold_watts: int = 50
    debounce_grid_seconds: float = 10.0
    debounce_charge_seconds: float = 60.0
    http_bind: str = "0.0.0.0"
    http_port: int = 8080
    http_token: str = ""
    fcm_enabled: bool = True
    fcm_service_account: str = "/etc/deye-bridge/service-account.json"
    fcm_topic: str = "deye-status"
    fcm_retry_minutes: float = 120.0
    heartbeat_minutes: float = 15.0

    @classmethod
    def from_env(cls, env: Optional[dict] = None) -> "Config":
        """Build the config from DEYE_* environment variables."""
        e = os.environ if env is None else env

        def get(name, default):
            v = e.get("DEYE_" + name)
            return default if v is None or v.strip() == "" else v.strip()

        missing = [n for n in ("DEYE_LOGGER_IP", "DEYE_LOGGER_SERIAL") if not e.get(n, "").strip()]
        if missing:
            raise SystemExit("Missing required setting(s): " + ", ".join(missing))
        d = cls(logger_ip=get("LOGGER_IP", ""), logger_serial=int(get("LOGGER_SERIAL", "0")))
        for f in fields(cls):
            if f.name in ("logger_ip", "logger_serial"):
                continue
            raw = get(f.name.upper(), None)
            if raw is None:
                continue
            cur = getattr(d, f.name)
            if isinstance(cur, bool):
                val = raw.lower() in ("1", "true", "yes", "on")
            else:
                val = type(cur)(raw)
            setattr(d, f.name, val)
        return d


# --------------------------------------------------------------------------
# Inverter reading
# --------------------------------------------------------------------------

@dataclass
class Reading:
    running_state: int
    grid_voltage: float
    battery_soc: int
    battery_power: int
    grid_relay: int


class Inverter:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._conn = None

    def _connect(self):
        self._conn = PySolarmanV5(
            self.cfg.logger_ip,
            self.cfg.logger_serial,
            port=self.cfg.logger_port,
            mb_slave_id=self.cfg.modbus_slave_id,
            verbose=False,
            socket_timeout=10,
        )

    def close(self):
        if self._conn is not None:
            try:
                self._conn.disconnect()
            except Exception:
                pass
            self._conn = None

    def read(self) -> Reading:
        if self._conn is None:
            self._connect()
        try:
            running = self._conn.read_holding_registers(REG_RUNNING_STATE, 1)[0]
            block = self._conn.read_holding_registers(REG_BLOCK_START, REG_BLOCK_LEN)
        except Exception:
            self.close()  # reconnect on the next poll
            raise

        def reg(addr: int) -> int:
            return block[addr - REG_BLOCK_START]

        return Reading(
            running_state=running,
            grid_voltage=reg(REG_GRID_VOLTAGE) / 10.0,
            battery_soc=reg(REG_BATTERY_SOC),
            battery_power=to_signed16(reg(REG_BATTERY_POWER)),
            grid_relay=reg(REG_GRID_RELAY),
        )


def classify(r: Reading, cfg: Config) -> str:
    on_grid = r.grid_relay == 1 and r.grid_voltage >= cfg.min_grid_voltage
    if not on_grid:
        return BATTERY
    if r.battery_power <= -cfg.charge_threshold_watts:
        return GRID_CHARGING
    return GRID


# --------------------------------------------------------------------------
# State machine with debounce
# --------------------------------------------------------------------------

@dataclass
class Snapshot:
    state: str = UNKNOWN
    previous_state: str = UNKNOWN
    changed_at: float = 0.0
    updated_at: float = 0.0
    battery_soc: Optional[int] = None
    battery_power: Optional[int] = None
    grid_voltage: Optional[float] = None
    grid_relay: Optional[int] = None
    running_state: Optional[int] = None
    online: bool = False


class StateTracker:
    """Commits a new state only after it has been seen continuously for the
    debounce period. Returns (old, new) from update() when a change commits."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.snap = Snapshot()
        self._candidate: Optional[str] = None
        self._candidate_since = 0.0
        self._last_ok = 0.0
        self.lock = threading.Lock()

    def _debounce_for(self, old: str, new: str) -> float:
        if old == UNKNOWN:
            return 0.0
        grid_side_changed = (old in ON_GRID_STATES) != (new in ON_GRID_STATES)
        return self.cfg.debounce_grid_seconds if grid_side_changed else self.cfg.debounce_charge_seconds

    def _consider(self, raw: str, now: float):
        snap = self.snap
        if raw == snap.state:
            self._candidate = None
            return None
        if raw != self._candidate:
            self._candidate = raw
            self._candidate_since = now
        if now - self._candidate_since >= self._debounce_for(snap.state, raw):
            old = snap.state
            snap.previous_state = old
            snap.state = raw
            snap.changed_at = now
            self._candidate = None
            return old, raw
        return None

    def update(self, reading: Optional[Reading], now: float):
        with self.lock:
            snap = self.snap
            if reading is None:
                if snap.state != UNKNOWN and now - self._last_ok >= self.cfg.offline_after_seconds:
                    snap.online = False
                    old = snap.state
                    snap.previous_state = old
                    snap.state = UNKNOWN
                    snap.changed_at = now
                    self._candidate = None
                    return old, UNKNOWN
                return None
            self._last_ok = now
            snap.online = True
            snap.updated_at = now
            snap.battery_soc = reading.battery_soc
            snap.battery_power = reading.battery_power
            snap.grid_voltage = reading.grid_voltage
            snap.grid_relay = reading.grid_relay
            snap.running_state = reading.running_state
            return self._consider(classify(reading, self.cfg), now)

    def snapshot(self) -> Snapshot:
        with self.lock:
            return Snapshot(**asdict(self.snap))


def grid_event(old: str, new: str) -> str:
    """'lost' / 'restored' when the grid side really changed, else ''."""
    if old in ON_GRID_STATES and new == BATTERY:
        return "lost"
    if old == BATTERY and new in ON_GRID_STATES:
        return "restored"
    return ""


# --------------------------------------------------------------------------
# FCM push
# --------------------------------------------------------------------------

class FcmSender(threading.Thread):
    """Sends data messages to an FCM topic. Change messages are retried until
    they get through (internet can be down for a while during an outage);
    heartbeats are sent once, best effort."""

    def __init__(self, cfg: Config):
        super().__init__(daemon=True, name="fcm")
        self.cfg = cfg
        self.q: "queue.Queue[tuple[dict, bool, float]]" = queue.Queue()
        self._creds = None
        self._project_id = None
        self._session = None

    def _init(self):
        self._creds = service_account.Credentials.from_service_account_file(
            self.cfg.fcm_service_account,
            scopes=["https://www.googleapis.com/auth/firebase.messaging"],
        )
        with open(self.cfg.fcm_service_account) as fh:
            self._project_id = json.load(fh)["project_id"]
        self._session = requests.Session()

    def _token(self) -> str:
        if not self._creds.valid:
            self._creds.refresh(Request())
        return self._creds.token

    def send(self, data: dict, important: bool):
        self.q.put(({k: "" if v is None else str(v) for k, v in data.items()}, important, time.time()))

    def _post(self, data: dict, important: bool):
        body = {
            "message": {
                "topic": self.cfg.fcm_topic,
                "data": data,
                "android": {
                    "priority": "HIGH" if important else "NORMAL",
                    "ttl": f"{int(self.cfg.fcm_retry_minutes * 60)}s",
                },
            }
        }
        url = f"https://fcm.googleapis.com/v1/projects/{self._project_id}/messages:send"
        resp = self._session.post(
            url, json=body, timeout=15,
            headers={"Authorization": f"Bearer {self._token()}"},
        )
        if resp.status_code >= 300:
            raise RuntimeError(f"FCM {resp.status_code}: {resp.text[:300]}")

    def run(self):
        self._init()
        pending: list = []  # important messages still waiting to go out
        delay = 5.0
        while True:
            try:
                timeout = delay if pending else None
                item = self.q.get(timeout=timeout)
                if item[1]:
                    pending.append(item)
                else:
                    try:
                        self._post(item[0], False)
                    except Exception as e:
                        log.info("Heartbeat push failed (ignored): %s", e)
            except queue.Empty:
                pass
            while pending:
                data, _, created = pending[0]
                if time.time() - created > self.cfg.fcm_retry_minutes * 60:
                    log.warning("Dropping push older than retry window: %s", data)
                    pending.pop(0)
                    continue
                try:
                    self._post(data, True)
                    log.info("Pushed: %s", data.get("state"))
                    pending.pop(0)
                    delay = 5.0
                except Exception as e:
                    log.warning("Push failed, will retry in %.0fs: %s", delay, e)
                    delay = min(delay * 2, 300.0)
                    break


# --------------------------------------------------------------------------
# HTTP /status
# --------------------------------------------------------------------------

def make_handler(tracker: StateTracker, token: str):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.split("?")[0] not in ("/status", "/"):
                self.send_error(404)
                return
            if token and self.headers.get("Authorization", "") != f"Bearer {token}":
                self.send_error(401)
                return
            body = json.dumps(asdict(tracker.snapshot())).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            log.debug("http: " + fmt, *args)

    return Handler


# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------

def payload(snap: Snapshot, event: str, grid_evt: str = "") -> dict:
    d = asdict(snap)
    d["event"] = event        # "change" or "heartbeat"
    d["grid_event"] = grid_evt  # "lost", "restored" or ""
    return d


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-e", "--env-file", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"),
                    help="path to the .env file (default: .env next to this script)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    load_dotenv(args.env_file)
    cfg = Config.from_env()

    tracker = StateTracker(cfg)
    inverter = Inverter(cfg)
    fcm: Optional[FcmSender] = None
    if cfg.fcm_enabled:
        fcm = FcmSender(cfg)
        fcm.start()

    httpd = ThreadingHTTPServer((cfg.http_bind, cfg.http_port), make_handler(tracker, cfg.http_token))
    threading.Thread(target=httpd.serve_forever, daemon=True, name="http").start()
    log.info("Serving /status on %s:%d", cfg.http_bind, cfg.http_port)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    last_heartbeat = 0.0
    fail_count = 0
    while not stop.is_set():
        now = time.time()
        try:
            reading = inverter.read()
            if fail_count:
                log.info("Logger reachable again after %d failed polls", fail_count)
            fail_count = 0
        except Exception as e:
            fail_count += 1
            if fail_count in (1, 10) or fail_count % 100 == 0:
                log.warning("Poll failed (%d in a row): %s", fail_count, e)
            reading = None

        change = tracker.update(reading, now)
        if change:
            old, new = change
            evt = grid_event(old, new)
            snap = tracker.snapshot()
            log.info("State %s -> %s (soc=%s%%, batt=%sW, grid=%sV)",
                     old, new, snap.battery_soc, snap.battery_power, snap.grid_voltage)
            if fcm:
                fcm.send(payload(snap, "change", evt), important=True)
            last_heartbeat = now
        elif fcm and cfg.heartbeat_minutes > 0 and now - last_heartbeat >= cfg.heartbeat_minutes * 60:
            fcm.send(payload(tracker.snapshot(), "heartbeat"), important=False)
            last_heartbeat = now

        stop.wait(cfg.poll_seconds)

    inverter.close()
    httpd.shutdown()
    log.info("Stopped")


if __name__ == "__main__":
    main()
