"""python -m unittest discover tests"""
import datetime as dt
import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import usage_gauge as ug


def s(cpu, gpu=None):
    return {"cpu": cpu, "ram_gb": 4.0, "ram_total_gb": 8.0, "gpu": gpu, "vram_gb": None,
            "vram_total_gb": None, "gpu_name": None}


class Readers(unittest.TestCase):
    def test_nvidia_line(self):
        g = ug.parse_nvidia("37, 5120, 20470, NVIDIA RTX A4500")
        self.assertEqual((g["load"], g["mem_gb"], g["name"]), (37.0, 5.0, "NVIDIA RTX A4500"))

    def test_nvidia_value_not_reported_is_none_not_zero(self):
        g = ug.parse_nvidia("[N/A], [N/A], [N/A], Some GPU")
        self.assertIsNone(g["load"])
        self.assertIsNone(g["mem_gb"])

    def test_engines_processes_add_up_engines_do_not(self):
        items = [("pid_1_luid_0_phys_0_eng_0_engtype_3D", 30.0), ("pid_2_luid_0_phys_0_eng_0_engtype_3D", 25.0),
                 ("pid_1_luid_0_phys_0_eng_1_engtype_VideoDecode", 40.0)]
        self.assertEqual(ug.busiest_engine(items), 55.0)
        self.assertEqual(ug.busiest_engine([]), 0.0)


class History(unittest.TestCase):
    def test_minutes_averages_restart_and_midnight(self):
        with tempfile.TemporaryDirectory() as d:
            folder, today = Path(d) / "h", dt.date.today()
            t = dt.datetime.combine(today, dt.time(12, 0))
            m = ug.Meter(None, folder)
            for sec, cpu, gpu in [(0, 10, 0), (30, 30, 20), (60, 50, 80), (120, 0, None)]:
                m.add(s(cpu, gpu), t + dt.timedelta(seconds=sec))
            st = m.state(t + dt.timedelta(seconds=121))
            self.assertEqual(st["series"], [["12:00", 20.0, 10.0], ["12:01", 50.0, 80.0]])
            self.assertEqual((st["today"]["cpu"], st["today"]["gpu_busy"], st["today"]["minutes"]), (35.0, 50, 2))
            # an hour later the last-5-minutes window is empty, not 0 %
            self.assertIsNone(m.state(t + dt.timedelta(hours=1, minutes=5))["w5"])
            # a new start reads the same day back, and skips a broken line
            with open(folder / f"{today}.jsonl", "a") as f:
                f.write('{"t": "20')
            self.assertEqual(len(ug.Meter(None, folder).rows), 2)
            # the next day starts empty
            n = t + dt.timedelta(days=1)
            m.add(s(1), n)
            m.add(s(1), n + dt.timedelta(minutes=1))
            self.assertEqual(len(m.state(n + dt.timedelta(minutes=1))["series"]), 1)

    def test_no_history_writes_nothing(self):
        m = ug.Meter(None, None)
        t = dt.datetime.now()
        m.add(s(1), t)
        m.add(s(1), t + dt.timedelta(minutes=1))
        self.assertEqual((len(m.rows), m.error), (1, ""))


class Page(unittest.TestCase):
    def test_answers_only_its_own_address(self):
        srv = ug.make_server(ug.Meter(None, None), 0)
        self.assertEqual(srv.server_address[0], "127.0.0.1")
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def get(path, host):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            c.request("GET", path, headers={"Host": host})
            r = c.getresponse()
            return r.status, r.read()
        try:
            self.assertEqual(get("/", "127.0.0.1")[0], 200)
            code, body = get("/state", f"localhost:{srv.server_port}")
            self.assertEqual((code, json.loads(body)["live"]), (200, None))
            self.assertEqual(get("/state", "evil.example")[0], 403)
            self.assertEqual(get("/../usage_gauge.py", "127.0.0.1")[0], 404)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
