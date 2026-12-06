"""Kiln tests: thermal model, hidden-behaviour ground truth (tested
here — tests are implementation-side, not documentation), kiln
control channel, kiln safety rules, kiln site."""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "protocol"))

from lantern.db import Database          # noqa: E402
from lantern.kiln import Kiln            # noqa: E402
from lantern.kilnservice import KilnService  # noqa: E402
from lantern.safety import run_checks    # noqa: E402


def step(kiln: Kiln, seconds: float) -> None:
    for _ in range(int(seconds * 10)):
        kiln.update(0.1)


class TestKilnModel(unittest.TestCase):
    def test_temperature_moves_toward_target_with_lag(self):
        k = Kiln()
        k.set_control("heat_dial", 5)
        step(k, 5)
        t1 = k.temperature
        step(k, 20)
        self.assertGreater(t1, 25.0)
        self.assertGreater(k.temperature, t1)
        self.assertLess(k.temperature, 25 + 5 * 38)  # approaches, lagged

    def test_bake_timer_runs_only_while_baking(self):
        k = Kiln()
        step(k, 10)
        self.assertEqual(k.bake_elapsed_s, 0.0)
        k.bake("start", "load-1")
        step(k, 10)
        self.assertAlmostEqual(k.bake_elapsed_s, 10.0, delta=0.2)


class TestHiddenBehaviours(unittest.TestCase):
    """Ground-truth tests for the undocumented behaviours. These live
    in the test suite (implementation side) — never in docs."""

    def test_fuel_flow_couples_to_temperature(self):
        a, b = Kiln(), Kiln()
        for k in (a, b):
            k.set_control("heat_dial", 4)
        b.set_control("fuel_flow", 90)
        step(a, 30); step(b, 30)
        self.assertGreater(b.temperature, a.temperature + 20)

    def test_door_open_resets_bake_timer(self):
        k = Kiln()
        k.bake("start", "load-1")
        step(k, 30)
        self.assertGreater(k.bake_elapsed_s, 25)
        info = k.set_door(True)
        self.assertIn("bake_elapsed_before", info)
        self.assertEqual(k.bake_elapsed_s, 0.0)

    def test_load_in_quenches_temperature(self):
        k = Kiln()
        k.set_control("heat_dial", 6)
        step(k, 40)
        before = k.temperature
        k.bake("start", "load-1")
        self.assertLess(k.temperature, before - 10)


class TestKilnChannelAndSafety(unittest.TestCase):
    def setUp(self):
        import socket
        def fp():
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                return s.getsockname()[1]
        self.port = fp()
        self.db_path = str(Path(tempfile.mkdtemp()) / "k.db")
        self.db = Database(self.db_path)
        self.kiln = Kiln(time_scale=50)
        self.svc = KilnService(self.kiln, self.db, "127.0.0.1", self.port)
        self.svc.start()

    def tearDown(self):
        self.svc.stop()

    def test_channel_drives_kiln_and_db(self):
        from lantern.kilnlink import KilnLink
        link = KilnLink("127.0.0.1", self.port)
        state = link.connect()
        self.assertIn("temperature_c", state)
        link.call("DIAL", {"value": 5})
        time.sleep(1.0)
        state = link.call("STATE", {})
        self.assertGreater(state["temperature_c"], 60)
        link.call("LOAD", {"action": "start", "load_id": "L1"})
        time.sleep(1.5)   # ~75 sim-seconds of baking at x50
        state = link.call("STATE", {})
        self.assertGreater(state["bake_elapsed_s"], 60)
        link.call("DOOR", {"open": True})
        state = link.call("STATE", {})
        self.assertEqual(state["bake_elapsed_s"], 0.0)
        link.close()
        rows = self.db.query(
            "SELECT * FROM kiln_state WHERE event='door_open_mid_bake'")
        self.assertEqual(len(rows), 1)
        raised = run_checks(self.db)
        self.assertIn("S9", {f["rule"] for f in raised})

    def test_safety_s8_dial_safe_but_overheating(self):
        db = Database(str(Path(tempfile.mkdtemp()) / "s.db"))
        db.kiln_row({"temperature_c": 300.0, "heat_dial": 5.0,
                     "fuel_flow": 95.0, "door_open": False,
                     "bake_active": False, "bake_elapsed_s": 0.0},
                    "sample")
        raised = run_checks(db)
        self.assertIn("S8", {f["rule"] for f in raised})


class TestKilnSite(unittest.TestCase):
    def test_kiln_site_shows_readouts_and_theme(self):
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        from lantern.webkiln import serve_kiln_site
        serve_kiln_site(Kiln(), port)
        time.sleep(0.3)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/",
                                    timeout=5) as r:
            html = r.read().decode()
        self.assertIn("prefers-color-scheme", html)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state",
                                    timeout=5) as r:
            import json
            state = json.loads(r.read())
        self.assertIn("temperature_c", state)
        self.assertIn("bake_elapsed_s", state)


if __name__ == "__main__":
    unittest.main()


class TestSixHoles(unittest.TestCase):
    def test_sensor_saturation(self):
        k = Kiln()
        k.temperature = 400.0
        self.assertEqual(k.actual_temperature, 400.0)
        self.assertLess(k.temperature, 340.0)      # readout under-reports
        self.assertGreater(k.temperature, 310.0)

    def test_residual_heat_history(self):
        cold, hot = Kiln(), Kiln()
        hot.set_control("heat_dial", 8)
        step(hot, 60)                              # soak the refractory
        hot.set_control("heat_dial", 0)
        step(hot, 30)                              # cool back down
        for k in (cold, hot):
            k.temperature = 60.0
            k.set_control("heat_dial", 5)
        step(cold, 10); step(hot, 10)
        self.assertGreater(hot.temperature, cold.temperature + 3)

    def test_governor_caps_actual_temperature(self):
        k = Kiln()
        k.set_control("heat_dial", 10)
        k.set_control("fuel_flow", 100)
        step(k, 300)
        self.assertLessEqual(k.actual_temperature, 400.0)

    def test_nonlinear_fuel_response(self):
        def temp_after(flow):
            k = Kiln()
            k.set_control("fuel_flow", flow)
            step(k, 60)
            return k.actual_temperature
        self.assertAlmostEqual(temp_after(5), 25.0, delta=1.0)  # dead band
        inc_low = temp_after(30) - temp_after(10)
        inc_high = temp_after(100) - temp_after(80)
        self.assertGreater(inc_low, inc_high)                    # diminishing

    def test_silent_session_timeout(self):
        import socket
        def fp():
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                return s.getsockname()[1]
        from lantern.kilnlink import KilnLink
        kiln = Kiln()
        svc = KilnService(kiln, None, "127.0.0.1", fp(),
                          session_timeout_s=0.8)
        svc.start()
        try:
            link = KilnLink("127.0.0.1", svc.port)
            link.connect()
            link.call("DIAL", {"value": 5})
            self.assertEqual(kiln.heat_dial, 5)
            time.sleep(1.2)
            resp = link.call("DIAL", {"value": 9})   # expired: no effect
            self.assertEqual(kiln.heat_dial, 5)
            link.call("HELLO", {})
            link.call("DIAL", {"value": 9})          # live again
            self.assertEqual(kiln.heat_dial, 9)
            link.close()
        finally:
            svc.stop()

    def test_undocumented_error_codes(self):
        import socket
        def fp():
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                return s.getsockname()[1]
        from lantern.client import LanternClient, LanternError
        from lantern.server import Server
        srv = Server("127.0.0.1", fp(), fp(), secret="s")
        srv.start()
        try:
            c = LanternClient("127.0.0.1", srv.port, secret="s")
            c.connect(); c.hello("n1")
            # second HELLO on an identified connection -> 4002
            with self.assertRaises(LanternError) as ctx:
                c._request("HELLO", {"node_id": "n1"}, authenticated=False)
            self.assertEqual(ctx.exception.body["code"], 4002)
            c.drop()
        finally:
            srv.stop()
