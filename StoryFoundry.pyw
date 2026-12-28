"""Windows desktop entry point. Opening the dashboard never starts production."""
import ctypes
import http.client
import os
from pathlib import Path
import subprocess
import time


ROOT = Path(__file__).resolve().parent
PORT = 8765


def ready(port):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
    try:
        try:
            connection.connect()
        except (ConnectionRefusedError, TimeoutError):
            return False
        connection.sock.settimeout(5)
        connection.request("GET", "/")
        response = connection.getresponse()
        if response.status != 200 or b'YT Tier-1 Studio' not in response.read(4096):
            raise RuntimeError(f"Another application is using port {port}.")
        return True
    finally:
        connection.close()


def ensure_server(port):
    if ready(port):
        return
    log = ROOT / "data" / "dashboard-startup.log"
    log.parent.mkdir(exist_ok=True)
    with log.open("ab") as output:
        server = subprocess.Popen(
            [str(ROOT / ".venv" / "Scripts" / "python.exe"), "-m",
             "yt_tier1_engine", "dashboard", "--port", str(port)],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        time.sleep(0.4)
        if ready(port):
            return
        if server.poll() is not None:
            break
    raise RuntimeError(f"The dashboard did not start. Check the log at\n{log}")


if __name__ == "__main__":
    try:
        ensure_server(PORT)
        os.startfile(f"http://127.0.0.1:{PORT}/")
    except Exception as error:
        ctypes.windll.user32.MessageBoxW(0, str(error), "StoryFoundry Dashboard", 0x10)
