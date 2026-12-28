#!/usr/bin/env python3
"""Banc de bout en bout sans Docker : moto (S3+DynamoDB), API, dispatcher, workers, splitter, sender.

Usage : python3 tests/e2e/run_e2e.py [--root DEPOT] [--only nom,...]
Prerequis : ffmpeg, moto[server], uvicorn, dependances des services. Whisper est un bouchon.
"""
import argparse, json, os, shutil, signal, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(HERE.parents[1]))
ap.add_argument("--only", default="")
args = ap.parse_args()
ROOT = Path(args.root)
PY = sys.executable
TOK = {"EDGE_NODE_TOKEN": "n" * 32, "ADMIN_TOKEN": "a" * 32, "READ_TOKEN": "r" * 32, "INTERNAL_TOKEN": "i" * 32}
S3_PORT, S3_PROXY, API_PORT, WAN_PORT = 14566, 14567, 18000, 18082


class Stack:
    def __init__(self, mode):
        self.dir = Path(tempfile.mkdtemp(prefix="vidp-e2e-"))
        self.mode = mode
        self.edge, self.cloud = self.dir / "edge", self.dir / "cloud"
        self.queue = self.dir / "queue"
        for d in (self.edge / "inbox", self.cloud, self.queue):
            d.mkdir(parents=True, exist_ok=True)
        self.wan, self.s3net = self.dir / "wan.mode", self.dir / "s3.mode"
        self.env = {**os.environ, **TOK, "PYTHONPATH": str(HERE / "stubs"), "PYTHONUNBUFFERED": "1",
                    "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test", "AWS_DEFAULT_REGION": "eu-west-3",
                    "AWS_ENDPOINT_URL": f"http://127.0.0.1:{S3_PROXY}", "CLOUD_QUEUE_DIR": str(self.queue),
                    "API_RESULT_URL": f"http://127.0.0.1:{API_PORT}/internal/cloud_result",
                    "CLOUD_API_URL": f"http://127.0.0.1:{WAN_PORT}/api/segments", "PIPELINE_MODE": mode,
                    "BATCH_MAX_WAIT_S": "1", "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
            self.env.pop(k, None)
        self.procs = {}

    def spawn(self, name, cmd, cwd=None):
        log = open(self.dir / f"{name}.log", "a")
        self.procs[name] = subprocess.Popen(cmd, env=self.env, cwd=cwd, stdout=log, stderr=subprocess.STDOUT)

    def service(self, name, rel, data):
        self.spawn(name, [PY, str(HERE / "run_service.py"), str(ROOT), rel, str(data)])

    def stop(self, name):
        p = self.procs.pop(name)
        p.send_signal(signal.SIGKILL)
        p.wait()

    def api(self):
        self.spawn("api", [PY, "-m", "uvicorn", "app:app", "--port", str(API_PORT), "--log-level", "warning"],
                   cwd=ROOT / "cloud/api-aggregator")
        self.wait(lambda: self.get("/health"), 30, "API /health")

    def sender(self):
        self.service("sender", "edge/buffer-sender/sender.py", self.edge)

    def dispatcher(self):
        self.service("dispatcher", "cloud/ai-worker/dispatcher.py", self.cloud)

    def start(self):
        self.spawn("moto", [str(Path(PY).parent / "moto_server"), "-p", str(S3_PORT)])
        time.sleep(2)
        self.spawn("s3proxy", [PY, str(HERE / "proxy.py"), str(S3_PROXY), str(S3_PORT), str(self.s3net)])
        self.spawn("wanproxy", [PY, str(HERE / "proxy.py"), str(WAN_PORT), str(API_PORT), str(self.wan)])
        time.sleep(0.5)
        self.api()
        self.dispatcher()
        self.service("cloud-lang", "edge/lang-subtitle/worker.py", self.cloud)
        self.service("cloud-animal", "edge/animal-detect/worker.py", self.cloud)
        self.sender()
        self.service("splitter", "edge/downscale-splitter/worker.py", self.edge)
        if self.mode != "cloud-only":
            self.service("lang", "edge/lang-subtitle/worker.py", self.edge)
            self.service("animal", "edge/animal-detect/worker.py", self.edge)

    def close(self):
        for n in list(self.procs):
            self.stop(n)

    def get(self, path):
        req = urllib.request.Request(f"http://127.0.0.1:{API_PORT}{path}", headers={"X-Read-Token": TOK["READ_TOKEN"]})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5) as r:
            return json.load(r)

    def items(self):
        try:
            return self.get("/api/segments")["items"]
        except Exception:
            return []

    def wait(self, cond, timeout, what):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if cond():
                    return True
            except Exception:
                pass
            time.sleep(0.5)
        raise AssertionError(f"delai depasse ({timeout}s) : {what}")

    def queue_rows(self):
        import sqlite3
        c = sqlite3.connect(self.edge / "buffer" / "buffer.db", timeout=10)
        try:
            return c.execute("SELECT segment_id, meta_status, media_status FROM queue").fetchall()
        finally:
            c.close()

    def inject(self, suffix="mp4", tag="a"):
        """Depot atomique d'une copie de la video de demo (tag = contenu distinct)."""
        tmp = self.dir / f"in_{tag}.{suffix}"
        codec = {"webm": ["-c:v", "libvpx", "-c:a", "libopus"], "avi": ["-c:v", "mpeg4", "-c:a", "mp3"]}.get(suffix, ["-c", "copy"])
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(ROOT / "demo/sample.mp4"), "-t", "20",
                        *codec, "-metadata", f"comment={tag}", str(tmp)], check=True)
        os.utime(tmp, (time.time() - 60,) * 2)
        os.replace(tmp, self.edge / "inbox" / f"demo_{tag}.{suffix}")

    def complete(self, n):
        it = self.items()
        return len(it) == n and all(i["status"] == "COMPLETED" for i in it)

    def settled(self, n):
        return self.complete(n) and all(m == "SENT" and v != "PENDING" for _, m, v in self.queue_rows())

    def report(self, t0):
        it = self.items()
        lat = sorted(int(i.get("e2e_latency_ms", 0)) for i in it)
        rows = self.queue_rows()
        return (f"segments={len(it)} uniques={len({i['segment_id'] for i in it})} "
                f"completes={sum(i['status']=='COMPLETED' for i in it)} "
                f"animaux={sorted({a['label'] for i in it for a in i.get('animals_detected', [])})} "
                f"e2e_ms[min/max]={lat[0] if lat else '-'}/{lat[-1] if lat else '-'} "
                f"file_edge={len(rows)} duree={time.monotonic()-t0:.0f}s")


def nominal(s):
    s.inject(tag="a")
    s.wait(lambda: s.settled(2), 90, "2 segments completes")


def wan_cut_and_restart(s):
    s.wan.write_text("down")
    s.inject(tag="cut")
    s.wait(lambda: len(s.queue_rows()) == 2, 90, "segments en file Edge")
    time.sleep(5)
    assert not s.items(), "rien ne doit atteindre le Cloud pendant la coupure"
    s.stop("sender"); s.sender()                      # redemarrage Edge pendant la coupure
    time.sleep(3)
    assert len(s.queue_rows()) == 2, "la file doit survivre au redemarrage"
    s.wan.write_text("up")
    s.wait(lambda: s.settled(2), 120, "reprise apres coupure")


def lost_ack(s):
    s.wan.write_text("noack")
    s.inject(tag="ack")
    s.wait(lambda: len(s.items()) >= 1, 90, "Cloud a recu sans que l'Edge le sache")
    time.sleep(4)
    s.wan.write_text("up")
    s.wait(lambda: s.settled(2), 180, "rejeu sans doublon")


def api_down(s):
    s.stop("api")
    s.inject(tag="api")
    time.sleep(12)
    s.api()
    s.wait(lambda: s.settled(2), 150, "reprise apres redemarrage API")


def storage_down(s):
    s.s3net.write_text("down")
    s.inject(tag="s3")
    time.sleep(25)
    assert all(m != "REJECTED" and m != "FAILED" for _, m, _ in s.queue_rows()), "abandon pendant panne S3"
    s.s3net.write_text("up")
    s.wait(lambda: s.settled(2), 200, "reprise apres panne stockage")


def cloud_restart_mid_task(s):
    """cloud-only : l'API tombe pendant que le Cloud analyse, puis revient."""
    s.inject(tag="mid")
    s.wait(lambda: len(list(s.queue.glob("*.task.json"))) >= 1, 90, "tache Cloud deposee")
    s.stop("dispatcher")
    s.dispatcher()                                     # dispatcher redemarre
    s.stop("api")
    time.sleep(8)                                      # resultat IA impossible a remettre
    s.api()
    s.wait(lambda: s.settled(2), 150, "analyse Cloud terminee apres redemarrage")


def formats(s):
    for ext in ("mkv", "mov", "ts", "avi", "webm"):
        s.inject(ext, ext)
    s.wait(lambda: s.settled(10), 300, "5 formats x 2 segments")


SCENARIOS = [("nominal_adaptive", "adaptive-hybrid", nominal), ("nominal_edge_first", "edge-first", nominal),
             ("nominal_cloud_only", "cloud-only", nominal), ("wan_cut_restart", "adaptive-hybrid", wan_cut_and_restart),
             ("lost_ack", "cloud-only", lost_ack), ("api_down", "adaptive-hybrid", api_down),
             ("storage_down", "edge-first", storage_down), ("cloud_restart_mid_task", "cloud-only", cloud_restart_mid_task),
             ("input_formats", "edge-first", formats)]

failed = 0
for name, mode, fn in SCENARIOS:
    if args.only and name not in args.only.split(","):
        continue
    st, t0 = Stack(mode), time.monotonic()
    try:
        st.start()
        fn(st)
        print(f"PASS {name:24} {st.report(t0)}", flush=True)
        shutil.rmtree(st.dir, ignore_errors=True)
    except Exception as e:
        failed += 1
        try:
            detail = st.report(t0)
        except Exception:
            detail = ""
        print(f"FAIL {name:24} {e} | {detail} | logs={st.dir}", flush=True)
    finally:
        st.close()
        time.sleep(1)
sys.exit(1 if failed else 0)
