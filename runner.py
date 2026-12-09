"""Keeps the assistant running in the background: starts ngrok + app.py with no windows,
restarts either one if it stops, and writes logs to the logs folder.

Started automatically at Windows login (see start_hidden.vbs in the Startup folder).
Stop everything:  double-click stop_assistant.bat
"""
import msvcrt
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
LOGS = HERE / "logs"
LOGS.mkdir(exist_ok=True)
NGROK = os.path.expandvars(
    r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Ngrok.Ngrok_Microsoft.Winget.Source_8wekyb3d8bbwe\ngrok.exe"
)
PYTHON = str(HERE / "venv" / "Scripts" / "python.exe")
NO_WINDOW = subprocess.CREATE_NO_WINDOW


def _public_url():
    for line in (HERE / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("PUBLIC_URL="):
            return line.split("=", 1)[1].strip()
    return ""


def log(msg):
    with open(LOGS / "runner.log", "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def _rotate(path, max_bytes=5_000_000):
    if path.exists() and path.stat().st_size > max_bytes:
        path.replace(path.with_suffix(".old.log"))


def start(name, cmd):
    path = LOGS / f"{name}.log"
    _rotate(path)
    out = open(path, "a", encoding="utf-8", errors="replace")
    out.write(f"\n===== started {datetime.now():%Y-%m-%d %H:%M:%S} =====\n")
    out.flush()
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    log(f"starting {name}")
    return subprocess.Popen(cmd, cwd=HERE, stdout=out, stderr=subprocess.STDOUT,
                            creationflags=NO_WINDOW, env=env)


def main():
    # Only one copy may run (two copies would send every reminder twice)
    lock = open(LOGS / "runner.lock", "w")
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        sys.exit(0)
    (LOGS / "runner.pid").write_text(str(os.getpid()))

    url = _public_url()
    ngrok_cmd = [NGROK, "http", "5000", "--log", "stdout"] + ([f"--url={url}"] if url else [])
    specs = {"ngrok": ngrok_cmd, "app": [PYTHON, "app.py"]}
    procs = {name: start(name, cmd) for name, cmd in specs.items()}
    while True:
        time.sleep(10)
        if (LOGS / "stop").exists():
            (LOGS / "stop").unlink()
            log("stop requested")
            for p in procs.values():  # /T also ends child processes
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,
                               creationflags=NO_WINDOW)
            return
        for name, p in procs.items():
            if p.poll() is not None:
                log(f"{name} exited with code {p.returncode}; restarting in 5 s")
                time.sleep(5)
                procs[name] = start(name, specs[name])


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"runner crashed: {e!r}")
        raise
