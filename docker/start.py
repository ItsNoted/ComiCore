"""Run the loopback-only backend and HTTP edge in the same container."""
import os
import signal
import subprocess
import sys
import time
from comicore_gcd_seed import seed_gcd_index

seed_gcd_index()

if os.environ.get("COMICS_LAN") == "172.31.86.0/24" and os.environ.get("COMICS_HOST", "0.0.0.0") == "0.0.0.0":
    os.execvp("python3", ["python3", "server.py"])

os.environ.update(COMICS_HOST="127.0.0.1", COMICS_LAN="127.0.0.0/8", COMICS_PORT="18872")
os.environ.setdefault("COMICORE_HOST", "localhost")
os.environ.setdefault("COMICORE_ORIGIN", f"http://{os.environ['COMICORE_HOST']}:18872")
children = []

def stop(signum=None, frame=None):
    for child in children:
        if child.poll() is None:
            child.terminate()
    for child in children:
        try:
            child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
    sys.exit(0 if signum else 1)

signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
try:
    children.append(subprocess.Popen(["python3", "server.py"]))
    children.append(subprocess.Popen(["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]))
    while all(child.poll() is None for child in children):
        time.sleep(0.2)
finally:
    stop()
