#!/usr/bin/env python3
"""Smoke test of the real entrypoint: python app.py and python app.py --poll."""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CALLS = []
POLL_UPDATES = [{
    "update_id": 1,
    "message": {
        "message_id": 1,
        "chat": {"id": 777, "type": "private"},
        "date": int(time.time()),
        "text": "https://www.amazon.eg/dp/B08N5WRWNW?ref=junk",
    },
}]


class Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(n)
        method = self.path.rsplit("/", 1)[-1]
        try:
            params = json.loads(raw.decode() or "{}")
        except json.JSONDecodeError:
            params = {}
        if method == "getUpdates":
            result = POLL_UPDATES[:]
            POLL_UPDATES.clear()
            body = json.dumps({"ok": True, "result": result}).encode()
        else:
            CALLS.append({"method": method, "params": params})
            body = json.dumps({"ok": True, "result": {"message_id": len(CALLS)}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
fake_port = fake.server_address[1]
threading.Thread(target=fake.serve_forever, daemon=True).start()

env = dict(os.environ)
env.update({
    "BOT_TOKEN": "42:SMOKE",
    "AFFILIATE_TAG": "smoke-21",
    "MARKETPLACE": "amazon.eg",
    "TELEGRAM_API_BASE": "http://127.0.0.1:%d" % fake_port,
    "TELEGRAM_WEBHOOK_SECRET": "shh",
    "SYNC_UPDATES": "1",
    "PORT": "8971",
    "LOG_LEVEL": "WARNING",
})

# ---- webhook mode
proc = subprocess.Popen([sys.executable, "app.py"], cwd=HERE, env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
time.sleep(1.5)
try:
    with urllib.request.urlopen("http://127.0.0.1:8971/", timeout=5) as r:
        print("health:", r.read().decode())
    update = {
        "update_id": 9,
        "message": {
            "message_id": 9,
            "chat": {"id": 777, "type": "private"},
            "date": int(time.time()),
            "text": "https://www.amazon.eg/Some-Title/dp/B08N5WRWNW/ref=x?qid=1&tag=other-21",
        },
    }
    req = urllib.request.Request(
        "http://127.0.0.1:8971/telegram",
        data=json.dumps(update).encode(),
        headers={"Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "shh"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        print("webhook:", r.status, r.read().decode())
    time.sleep(0.6)
    print("calls:", json.dumps(CALLS, ensure_ascii=False))
finally:
    proc.terminate()
    proc.wait(timeout=10)

# ---- polling mode
CALLS.clear()
POLL_UPDATES.clear()
POLL_UPDATES.append({
    "update_id": 2,
    "message": {
        "message_id": 2,
        "chat": {"id": 777, "type": "private"},
        "date": int(time.time()),
        "text": "https://www.amazon.eg/dp/B08N5WRWNW?ref=junk",
    },
})
env2 = dict(env)
env2.pop("SYNC_UPDATES", None)
proc = subprocess.Popen([sys.executable, "app.py", "--poll"], cwd=HERE, env=env2,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
time.sleep(2.5)
proc.terminate()
out = proc.communicate(timeout=10)[0].decode("utf-8", "replace")
print("poll calls:", json.dumps(CALLS, ensure_ascii=False))
print("poll log tail:", out.strip().splitlines()[-2:] if out.strip() else [])

ok = bool(CALLS) and any("smoke-21" in c["params"].get("text", "") for c in CALLS)
print("SMOKE", "PASS" if ok else "FAIL")
fake.shutdown()
sys.exit(0 if ok else 1)
