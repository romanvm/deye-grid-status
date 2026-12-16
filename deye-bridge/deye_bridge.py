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
import argparse
import contextlib
import json
import logging
import os
import queue
import signal
import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, replace
from enum import StrEnum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Literal, NamedTuple, Self
from urllib.parse import urlsplit

import requests
from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from pysolarmanv5 import PySolarmanV5

log = logging.getLogger("deye-bridge")

# Default location of .env and service-account.json: next to this script
SCRIPT_DIR = Path(__file__).resolve().parent


class State(StrEnum):
    """Power state; the values are the wire format shared with the app."""
    GRID = "grid"
    GRID_CHARGING = "grid_charging"
    BATTERY = "battery"
    UNKNOWN = "unknown"


ON_GRID_STATES = frozenset({State.GRID, State.GRID_CHARGING})

type Change = tuple[State, State]                    # (old, new)
type GridEvent = Literal["lost", "restored", ""]
type PushEvent = Literal["change", "heartbeat"]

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

TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


@dataclass(frozen=True, slots=True)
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
    fcm_service_account: Path = SCRIPT_DIR / "service-account.json"
    fcm_topic: str = "deye-status"
    fcm_retry_minutes: float = 120.0
    heartbeat_minutes: float = 15.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
        """Build the config from DEYE_* environment variables (field foo_bar <- DEYE_FOO_BAR).

        Empty values count as unset. Each value is converted with the field's type.
        """
        e = os.environ if env is None else env

        def get(name: str) -> str | None:
            return e.get(f"DEYE_{name.upper()}", "").strip() or None

        missing = [f"DEYE_{n.upper()}" for n in ("logger_ip", "logger_serial") if get(n) is None]
        if missing:
            raise SystemExit(f"Missing required setting(s): {', '.join(missing)}")

        values: dict[str, object] = {}
        for f in fields(cls):
            if (raw := get(f.name)) is None:
                continue
            values[f.name] = raw.lower() in TRUE_VALUES if f.type is bool else f.type(raw)
        return cls(**values)


# --------------------------------------------------------------------------
# Inverter reading
# --------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Reading:
    running_state: int
    grid_voltage: float
    battery_soc: int
    battery_power: int
    grid_relay: int


class Inverter:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._conn: PySolarmanV5 | None = None

    def _connect(self) -> PySolarmanV5:
        return PySolarmanV5(
            self.cfg.logger_ip,
            self.cfg.logger_serial,
            port=self.cfg.logger_port,
            mb_slave_id=self.cfg.modbus_slave_id,
            verbose=False,
            socket_timeout=10,
        )

    def close(self) -> None:
        if self._conn is not None:
            with contextlib.suppress(Exception):
                self._conn.disconnect()
            self._conn = None

    def read(self) -> Reading:
        if self._conn is None:
            self._conn = self._connect()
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


def classify(r: Reading, cfg: Config) -> State:
    on_grid = r.grid_relay == 1 and r.grid_voltage >= cfg.min_grid_voltage
    if not on_grid:
        return State.BATTERY
    if r.battery_power <= -cfg.charge_threshold_watts:
        return State.GRID_CHARGING
    return State.GRID


# --------------------------------------------------------------------------
# State machine with debounce
# --------------------------------------------------------------------------

@dataclass(slots=True)
class Snapshot:
    state: State = State.UNKNOWN
    previous_state: State = State.UNKNOWN
    changed_at: float = 0.0
    updated_at: float = 0.0
    battery_soc: int | None = None
    battery_power: int | None = None
    grid_voltage: float | None = None
    grid_relay: int | None = None
    running_state: int | None = None
    online: bool = False


class StateTracker:
    """Commits a new state only after it has been seen continuously for the
    debounce period. update() returns (old, new) when a change commits."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.snap = Snapshot()
        self._candidate: State | None = None
        self._candidate_since = 0.0
        self._last_ok = 0.0
        self.lock = threading.Lock()

    def _debounce_for(self, old: State, new: State) -> float:
        if old == State.UNKNOWN:
            return 0.0
        grid_side_changed = (old in ON_GRID_STATES) != (new in ON_GRID_STATES)
        return self.cfg.debounce_grid_seconds if grid_side_changed else self.cfg.debounce_charge_seconds

    def _consider(self, raw: State, now: float) -> Change | None:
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

    def update(self, reading: Reading | None, now: float) -> Change | None:
        with self.lock:
            snap = self.snap
            if reading is None:
                if snap.state != State.UNKNOWN and now - self._last_ok >= self.cfg.offline_after_seconds:
                    snap.online = False
                    old = snap.state
                    snap.previous_state = old
                    snap.state = State.UNKNOWN
                    snap.changed_at = now
                    self._candidate = None
                    return old, State.UNKNOWN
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
            return replace(self.snap)


def grid_event(old: State, new: State) -> GridEvent:
    """'lost' / 'restored' when the grid side really changed, else ''."""
    if old in ON_GRID_STATES and new == State.BATTERY:
        return "lost"
    if old == State.BATTERY and new in ON_GRID_STATES:
        return "restored"
    return ""


# --------------------------------------------------------------------------
# FCM push
# --------------------------------------------------------------------------

class Push(NamedTuple):
    data: dict[str, str]
    important: bool
    created: float


class FcmSender(threading.Thread):
    """Sends data messages to an FCM topic. Change messages are retried until
    they get through (internet can be down for a while during an outage);
    heartbeats are sent once, best effort."""

    def __init__(self, cfg: Config) -> None:
        super().__init__(daemon=True, name="fcm")
        self.cfg = cfg
        self.q: queue.Queue[Push] = queue.Queue()
        self._creds: service_account.Credentials | None = None
        self._project_id: str | None = None
        self._session: requests.Session | None = None

    def _init(self) -> None:
        info = json.loads(self.cfg.fcm_service_account.read_text(encoding="utf-8"))
        self._creds = service_account.Credentials.from_service_account_info(
            info,
            scopes=["https://www.googleapis.com/auth/firebase.messaging"],
        )
        self._project_id = info["project_id"]
        self._session = requests.Session()

    def _token(self) -> str:
        if not self._creds.valid:
            self._creds.refresh(Request())
        return self._creds.token

    def send(self, data: Mapping[str, object], important: bool) -> None:
        """Queue a message. FCM data values must be strings; None becomes ""."""
        strings = {k: "" if v is None else str(v) for k, v in data.items()}
        self.q.put(Push(strings, important, time.time()))

    def _post(self, data: dict[str, str], important: bool) -> None:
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

    def run(self) -> None:
        self._init()
        pending: deque[Push] = deque()  # important messages still waiting to go out
        delay = 5.0
        while True:
            try:
                item = self.q.get(timeout=delay if pending else None)
                if item.important:
                    pending.append(item)
                else:
                    try:
                        self._post(item.data, False)
                    except Exception as e:
                        log.info("Heartbeat push failed (ignored): %s", e)
            except queue.Empty:
                pass
            while pending:
                data, _, created = pending[0]
                if time.time() - created > self.cfg.fcm_retry_minutes * 60:
                    log.warning("Dropping push older than retry window: %s", data)
                    pending.popleft()
                    continue
                try:
                    self._post(data, True)
                    log.info("Pushed: %s", data.get("state"))
                    pending.popleft()
                    delay = 5.0
                except Exception as e:
                    log.warning("Push failed, will retry in %.0fs: %s", delay, e)
                    delay = min(delay * 2, 300.0)
                    break


# --------------------------------------------------------------------------
# HTTP /status
# --------------------------------------------------------------------------

def make_handler(tracker: StateTracker, token: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if urlsplit(self.path).path not in ("/status", "/"):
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

        def log_message(self, format: str, *args: object) -> None:
            log.debug("http: " + format, *args)

    return Handler


# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------

def payload(snap: Snapshot, event: PushEvent, grid_evt: GridEvent = "") -> dict[str, object]:
    d = asdict(snap)
    d["event"] = event
    d["grid_event"] = grid_evt
    return d


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-e", "--env-file", type=Path, default=SCRIPT_DIR / ".env",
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
    fcm: FcmSender | None = None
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

        if (change := tracker.update(reading, now)) is not None:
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
