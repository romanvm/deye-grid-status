"""Tests for the bridge state logic. Run: python3 -m unittest test_bridge.py"""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import deye_bridge as b

CFG = b.Config(logger_ip="x", logger_serial=1)


def r(relay=1, volts=230.0, batt=0, soc=80):
    return b.Reading(running_state=2, grid_voltage=volts, battery_soc=soc, battery_power=batt, grid_relay=relay)


class ClassifyTest(unittest.TestCase):
    def test_states(self):
        self.assertEqual(b.classify(r(batt=-2078), CFG), b.State.GRID_CHARGING)  # Roman's real reading
        self.assertEqual(b.classify(r(batt=-20), CFG), b.State.GRID)
        self.assertEqual(b.classify(r(batt=300), CFG), b.State.GRID)
        self.assertEqual(b.classify(r(relay=0, batt=800), CFG), b.State.BATTERY)
        self.assertEqual(b.classify(r(relay=1, volts=0.0), CFG), b.State.BATTERY)

    def test_signed(self):
        self.assertEqual(b.to_signed16(65536 - 2078), -2078)
        self.assertEqual(b.to_signed16(500), 500)


class TrackerTest(unittest.TestCase):
    def test_first_reading_commits_immediately(self):
        t = b.StateTracker(CFG)
        self.assertEqual(t.update(r(batt=-2000), 0), (b.State.UNKNOWN, b.State.GRID_CHARGING))

    def test_grid_loss_debounced(self):
        t = b.StateTracker(CFG)
        t.update(r(), 0)
        self.assertIsNone(t.update(r(relay=0), 5))
        self.assertIsNone(t.update(r(relay=0), 10))       # 5 s so far
        self.assertEqual(t.update(r(relay=0), 15), (b.State.GRID, b.State.BATTERY))
        self.assertEqual(b.grid_event(b.State.GRID, b.State.BATTERY), "lost")

    def test_flicker_ignored(self):
        t = b.StateTracker(CFG)
        t.update(r(), 0)
        self.assertIsNone(t.update(r(relay=0), 5))
        self.assertIsNone(t.update(r(), 10))
        self.assertIsNone(t.update(r(relay=0), 20))
        self.assertEqual(t.snapshot().state, b.State.GRID)

    def test_charging_uses_longer_debounce(self):
        t = b.StateTracker(CFG)
        t.update(r(), 0)
        self.assertIsNone(t.update(r(batt=-1000), 5))
        self.assertIsNone(t.update(r(batt=-1000), 40))
        self.assertEqual(t.update(r(batt=-1000), 65), (b.State.GRID, b.State.GRID_CHARGING))
        self.assertEqual(b.grid_event(b.State.GRID, b.State.GRID_CHARGING), "")

    def test_offline_then_back(self):
        t = b.StateTracker(CFG)
        t.update(r(), 0)
        self.assertIsNone(t.update(None, 30))
        self.assertEqual(t.update(None, 95), (b.State.GRID, b.State.UNKNOWN))
        self.assertFalse(t.snapshot().online)
        self.assertEqual(t.update(r(), 100), (b.State.UNKNOWN, b.State.GRID))
        self.assertEqual(b.grid_event(b.State.UNKNOWN, b.State.GRID), "")


class HttpTest(unittest.TestCase):
    def test_status_and_token(self):
        t = b.StateTracker(CFG)
        t.update(r(batt=-2078, soc=85), 0)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), b.make_handler(t, "secret"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_port}/status"
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(url)
        req = urllib.request.Request(url, headers={"Authorization": "Bearer secret"})
        data = json.load(urllib.request.urlopen(req))
        self.assertEqual(data["state"], "grid_charging")
        self.assertEqual(data["battery_soc"], 85)
        srv.shutdown()


class EnvTest(unittest.TestCase):
    def test_from_env(self):
        c = b.Config.from_env({"DEYE_LOGGER_IP": "192.168.1.50", "DEYE_LOGGER_SERIAL": "2712345678",
                               "DEYE_POLL_SECONDS": "3", "DEYE_FCM_ENABLED": "false",
                               "DEYE_HTTP_PORT": "9000", "DEYE_HTTP_TOKEN": ""})
        self.assertEqual((c.logger_ip, c.logger_serial, c.poll_seconds, c.fcm_enabled, c.http_port),
                         ("192.168.1.50", 2712345678, 3.0, False, 9000))

    def test_missing_required(self):
        with self.assertRaises(SystemExit):
            b.Config.from_env({"DEYE_LOGGER_IP": "1.2.3.4"})

    def test_service_account_default_next_to_script(self):
        required = {"DEYE_LOGGER_IP": "1.2.3.4", "DEYE_LOGGER_SERIAL": "1"}
        script_dir = Path(b.__file__).resolve().parent
        self.assertEqual(b.Config.from_env(required).fcm_service_account,
                         script_dir / "service-account.json")
        c = b.Config.from_env(dict(required, DEYE_FCM_SERVICE_ACCOUNT="/srv/key.json"))
        self.assertEqual(c.fcm_service_account, Path("/srv/key.json"))

    def test_dotenv_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as fh:
            fh.write('# c\nDEYE_T_A=1.2.3.4\nexport DEYE_T_B="27 1"\nDEYE_T_C=5 # note\n')
        b.load_dotenv(fh.name)
        self.assertEqual((os.environ["DEYE_T_A"], os.environ["DEYE_T_B"], os.environ["DEYE_T_C"]),
                         ("1.2.3.4", "27 1", "5"))


class FcmTest(unittest.TestCase):
    def test_payload_strings(self):
        cfg = b.Config(logger_ip="x", logger_serial=1)
        s = b.FcmSender(cfg)
        sent = []
        s._post = lambda data, important: sent.append((data, important))
        t = b.StateTracker(CFG)
        t.update(r(), 0)
        s.send(b.payload(t.snapshot(), "change", "lost"), True)
        data, imp, _ = s.q.get_nowait()
        self.assertTrue(all(isinstance(v, str) for v in data.values()))
        self.assertEqual(data["grid_event"], "lost")
        self.assertEqual(data["state"], "grid")  # StrEnum goes out as its plain value
        self.assertEqual(data["online"], "True")


if __name__ == "__main__":
    unittest.main()
