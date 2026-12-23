#!/usr/bin/env python3
"""usage-gauge: see how much of your own computer is in use.

Samples CPU, memory and GPU every two seconds and shows them as two dials on a page
that only this computer can open. One line per minute is kept in a local folder, so
the page can also show the last hour and the whole day.

    pip install psutil
    python usage_gauge.py                  start, and open the page in the browser
    python usage_gauge.py --once           print one reading and exit
    python usage_gauge.py --help           all options

GPU: NVIDIA cards are read with nvidia-smi (Windows and Linux). On Windows, other cards
are read from the system's own GPU counters. Elsewhere the GPU dial shows "no reading".

Copyright (C) 2026 tagmac.dev
SPDX-License-Identifier: AGPL-3.0-or-later
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    import psutil
except ImportError:
    sys.exit("usage-gauge needs one package: python -m pip install psutil")

PAGE = Path(__file__).resolve().parent / "gauge.html"
SAMPLE_S = 2
BUSY = 20                       # a minute counts as "GPU busy" from this load on, in %
GB = 2 ** 30


# ---------------------------------------------------------------- GPU readers
# A reader's read() returns {"name", "load", "mem_gb", "mem_total_gb"}; a value it cannot measure is None.

def number(text):
    try:
        return float(text)
    except ValueError:          # nvidia-smi writes "[N/A]" for what a card does not report
        return None


def parse_nvidia(line):
    # the name is last, so a comma inside it cannot shift the numbers
    load, used, total, name = [x.strip() for x in line.split(",", 3)]
    used, total = number(used), number(total)
    return {"name": name, "load": number(load),
            "mem_gb": None if used is None else used / 1024,
            "mem_total_gb": None if total is None else total / 1024}


class Nvidia:
    def __init__(self, index=0):
        self.exe = shutil.which("nvidia-smi")
        if not self.exe:
            raise OSError("nvidia-smi not found")
        self.index = index
        self.read()             # fails here if the driver is not running or the card does not exist

    def read(self):
        r = subprocess.run(
            [self.exe, f"--id={self.index}", "--format=csv,noheader,nounits",
             "--query-gpu=utilization.gpu,memory.used,memory.total,name"],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode or not r.stdout.strip():
            raise OSError((r.stdout + r.stderr).strip()[:200] or "nvidia-smi gave no answer")
        return parse_nvidia(r.stdout.strip().splitlines()[0])


def busiest_engine(items):
    """Load of the busiest GPU engine, as Task Manager shows it.

    items: (instance name, %) pairs, one per process and engine. Processes on the same
    engine add up; different engines (3D, video decode, copy...) run side by side, so
    the highest one is the answer, not their sum.
    """
    engines = {}
    for name, value in items:
        engine = re.sub(r"^pid_\d+_", "", name)
        engines[engine] = engines.get(engine, 0.0) + value
    return min(100.0, max(engines.values(), default=0.0))


class WindowsCounters:
    """Any GPU on Windows 10 (1709) or later, through the PDH performance counters."""

    PATHS = {"load": r"\GPU Engine(*)\Utilization Percentage",
             "own": r"\GPU Adapter Memory(*)\Dedicated Usage",
             "shared": r"\GPU Adapter Memory(*)\Shared Usage"}
    FMT_DOUBLE = 0x200
    MORE_DATA = 0x800007D2

    def __init__(self):
        import ctypes as c
        from ctypes import wintypes as w

        class Item(c.Structure):    # PDH_FMT_COUNTERVALUE_ITEM_W
            _fields_ = [("name", w.LPWSTR), ("status", w.DWORD), ("value", c.c_double)]

        self.c, self.w, self.Item, self.pdh = c, w, Item, c.WinDLL("pdh")
        self.pdh.PdhAddEnglishCounterW.argtypes = [w.HANDLE, w.LPCWSTR, c.c_size_t, c.POINTER(w.HANDLE)]
        self.pdh.PdhCollectQueryData.argtypes = [w.HANDLE]
        self.pdh.PdhGetFormattedCounterArrayW.argtypes = [
            w.HANDLE, w.DWORD, c.POINTER(w.DWORD), c.POINTER(w.DWORD), c.c_void_p]
        self.query = w.HANDLE()
        self._check(self.pdh.PdhOpenQueryW(None, 0, c.byref(self.query)))
        self.counters = {}
        for key, path in self.PATHS.items():
            h = w.HANDLE()
            self._check(self.pdh.PdhAddEnglishCounterW(self.query, path, 0, c.byref(h)))
            self.counters[key] = h
        self._check(self.pdh.PdhCollectQueryData(self.query))   # load needs two collections
        self.name = self._name()

    @staticmethod
    def _check(rc):
        if rc:
            raise OSError(f"Windows GPU counters: error 0x{rc & 0xFFFFFFFF:08X}")

    def _items(self, key):
        c, w = self.c, self.w
        for _ in range(5):          # processes come and go between the two calls
            size, count = w.DWORD(0), w.DWORD(0)
            args = (self.counters[key], self.FMT_DOUBLE, c.byref(size), c.byref(count))
            rc = self.pdh.PdhGetFormattedCounterArrayW(*args, None) & 0xFFFFFFFF
            if rc != self.MORE_DATA:
                self._check(rc)
                return []
            buf = c.create_string_buffer(size.value)
            rc = self.pdh.PdhGetFormattedCounterArrayW(*args, buf) & 0xFFFFFFFF
            if rc == self.MORE_DATA:
                continue
            self._check(rc)
            rows = c.cast(buf, c.POINTER(self.Item))
            return [(rows[i].name, rows[i].value) for i in range(count.value) if rows[i].status in (0, 1)]
        raise OSError("Windows GPU counters keep changing")

    @staticmethod
    def _name():
        import winreg
        names = set()
        base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        for i in range(16):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{base}\{i:04d}") as k:
                    names.add(winreg.QueryValueEx(k, "DriverDesc")[0])
            except OSError:
                continue
        names.discard("Microsoft Basic Display Adapter")
        return names.pop() if len(names) == 1 else "GPU"    # with several cards the counters do not say which

    def read(self):
        self._check(self.pdh.PdhCollectQueryData(self.query))
        used = sum(v for key in ("own", "shared") for _, v in self._items(key))
        return {"name": self.name, "load": busiest_engine(self._items("load")),
                "mem_gb": used / GB, "mem_total_gb": None}


def find_gpu(index=0):
    """(reader or None, why there is none)"""
    why = []
    for make in [lambda: Nvidia(index)] + ([WindowsCounters] if os.name == "nt" else []):
        try:
            return make(), ""
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            why.append(str(e))
    return None, "; ".join(why)


# ---------------------------------------------------------------- sampling
FIELDS = ("cpu", "ram_gb", "gpu", "vram_gb")


def sample(gpu):
    m = psutil.virtual_memory()
    s = {"cpu": psutil.cpu_percent(), "ram_gb": (m.total - m.available) / GB, "ram_total_gb": m.total / GB,
         "gpu": None, "vram_gb": None, "vram_total_gb": None, "gpu_name": None}
    if gpu:
        try:
            g = gpu.read()
            s.update(gpu=g["load"], vram_gb=g["mem_gb"], vram_total_gb=g["mem_total_gb"], gpu_name=g["name"])
        except (OSError, ValueError, subprocess.SubprocessError):
            pass                # this sample has no GPU reading; the next one tries again
    return s


def mean(values):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 2) if values else None


def window(rows, now, minutes):
    """Averages over the minutes that were measured. Minutes without a line are left out, not counted as 0."""
    since = (now - dt.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M")
    return averages([r for r in rows if r["t"] > since])


def averages(rows):
    if not rows:
        return None
    out = {k: mean([r.get(k) for r in rows]) for k in FIELDS}
    loads = [r["gpu"] for r in rows if r.get("gpu") is not None]
    out["minutes"] = len(rows)
    out["gpu_busy"] = round(100 * sum(x >= BUSY for x in loads) / len(loads)) if loads else None
    return out


class Meter:
    def __init__(self, gpu, folder):
        self.gpu, self.folder = gpu, folder
        self.lock = threading.Lock()
        self.samples, self.minute = [], None        # samples of the minute that is running
        self.live, self.error = None, ""
        self.day = dt.date.today().isoformat()
        self.rows = self._load(self.day)

    def _load(self, day):
        rows = []
        if self.folder:
            try:
                lines = (self.folder / f"{day}.jsonl").read_text(encoding="utf-8").splitlines()
            except OSError:
                return rows
            for line in lines:
                try:
                    row = json.loads(line)
                    if row["t"].startswith(day):
                        rows.append(row)
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue    # a line cut short by a power loss
        return rows

    def add(self, s, now):
        with self.lock:
            minute = now.strftime("%Y-%m-%dT%H:%M")
            if self.minute and minute != self.minute:
                self._close()
            self.minute = minute
            self.samples.append(s)
            self.live = dict(s, at=now.timestamp())

    def _close(self):
        row = {"t": self.minute, **{k: mean([s[k] for s in self.samples]) for k in FIELDS}}
        self.samples = []
        if row["t"][:10] != self.day:
            self.day, self.rows = row["t"][:10], []
        self.rows.append(row)
        if self.folder:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                with open(self.folder / f"{self.day}.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
                self.error = ""
            except OSError as e:
                self.error = f"history not saved: {e}"

    def state(self, now=None):
        now = now or dt.datetime.now()
        with self.lock:
            today = now.date().isoformat()
            rows = [r for r in self.rows if r["t"].startswith(today)]
            return {"live": self.live, "age": now.timestamp() - self.live["at"] if self.live else None,
                    "cores": os.cpu_count(), "error": self.error,
                    "w5": window(self.rows, now, 5), "w60": window(self.rows, now, 60), "today": averages(rows),
                    "series": [[r["t"][11:], r.get("cpu"), r.get("gpu")] for r in rows]}

    def run(self):
        psutil.cpu_percent()    # the first call has nothing to compare with
        while True:
            time.sleep(SAMPLE_S)
            try:
                self.add(sample(self.gpu), dt.datetime.now())
            except Exception as e:      # keep measuring; the page shows the age of the last reading
                self.error = repr(e)[:200]


# ---------------------------------------------------------------- page
def make_server(meter, port):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # Only this computer's own address is answered, so a web site cannot read the numbers
            # by pointing its own name at 127.0.0.1.
            host = self.headers.get("Host", "").rsplit(":", 1)[0]
            if host not in ("127.0.0.1", "localhost"):
                return self.reply(403, "text/plain", b"forbidden")
            if self.path == "/":
                return self.reply(200, "text/html; charset=utf-8", PAGE.read_bytes())
            if self.path == "/state":
                return self.reply(200, "application/json", json.dumps(meter.state()).encode())
            self.reply(404, "text/plain", b"not found")

        def reply(self, code, kind, body):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        # On Windows address reuse would let two copies share one port without an error.
        allow_reuse_address = os.name != "nt"

    return Server(("127.0.0.1", port), Handler)


def once(gpu):
    psutil.cpu_percent()
    time.sleep(1)
    s = sample(gpu)
    print(f"CPU         {s['cpu']:.0f} %")
    print(f"Memory      {s['ram_gb']:.1f} of {s['ram_total_gb']:.1f} GB")
    if s["gpu"] is None:
        print("GPU         no reading")
    else:
        print(f"GPU         {s['gpu']:.0f} %  ({s['gpu_name']})")
    if s["vram_gb"] is not None:
        total = f" of {s['vram_total_gb']:.1f}" if s["vram_total_gb"] else ""
        print(f"GPU memory  {s['vram_gb']:.1f}{total} GB")


def main():
    p = argparse.ArgumentParser(description="See how much of your own computer is in use.")
    p.add_argument("--port", type=int, default=8790, help="page address http://127.0.0.1:PORT (default 8790)")
    p.add_argument("--gpu", type=int, default=0, metavar="N", help="which NVIDIA card, as numbered by nvidia-smi")
    p.add_argument("--history", type=Path, default=Path.home() / ".usage-gauge", metavar="FOLDER",
                   help="where the minute lines are kept (default: .usage-gauge in your home folder)")
    p.add_argument("--no-history", action="store_true", help="write nothing to disk")
    p.add_argument("--no-browser", action="store_true", help="do not open the page")
    p.add_argument("--once", action="store_true", help="print one reading and exit")
    a = p.parse_args()

    gpu, why = find_gpu(a.gpu)
    if not gpu:
        print("GPU: no reading (" + why + ")", file=sys.stderr)
    if a.once:
        return once(gpu)

    meter = Meter(gpu, None if a.no_history else a.history)
    try:
        server = make_server(meter, a.port)
    except OSError as e:
        sys.exit(f"Port {a.port} is taken ({e}). Is usage-gauge already running? Otherwise try --port {a.port + 1}")
    url = f"http://127.0.0.1:{server.server_port}/"
    threading.Thread(target=meter.run, daemon=True).start()
    print(f"usage-gauge: {url}   (Ctrl+C stops it)", flush=True)
    if not a.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
