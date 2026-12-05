"""Native Phase 4 process supervisor for replica-specific faults."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


ROOT = Path(__file__).parents[1]
RUN_DIR = ROOT / ".run-supervisor"
LOG_DIR = ROOT / "logs"
PORTS = {"app1": 8001, "app2": 8002, "payment": 8003}


def _pid_path(name: str) -> Path:
    return RUN_DIR / f"{name}.pid"


def _pid(name: str) -> int | None:
    path = _pid_path(name)
    if not path.exists():
        return None
    try:
        return int(path.read_text())
    except ValueError:
        return None


def start(name: str, overrides: dict[str, str] | None = None) -> None:
    RUN_DIR.mkdir(exist_ok=True)
    LOG_DIR.mkdir(exist_ok=True)
    port = PORTS[name]
    env = os.environ.copy()
    env.update(overrides or {})
    if name != "payment":
        if env.get("APP_DATABASE_URL"):
            env["DATABASE_URL"] = env["APP_DATABASE_URL"]
        env["REPLICA_ID"] = f"replica-{port}"
        module = "app.main:app"
    else:
        if env.get("PROVIDER_DATABASE_URL"):
            env["PAYMENT_DATABASE_URL"] = env["PROVIDER_DATABASE_URL"]
            env["PAYMENT_SCHEMA_READY"] = "1"
        module = "harness.mock_payment.server:app"
    log = (LOG_DIR / f"supervisor-{name}.log").open("ab")
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", module, "--host", "127.0.0.1", "--port", str(port), "--log-level", "info"],
        cwd=ROOT,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    _pid_path(name).write_text(str(process.pid))
    print(f"started {name} pid={process.pid} port={port}")


def stop(name: str, sig: int = signal.SIGTERM) -> None:
    pid = _pid(name)
    if pid is None:
        return
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        pass
    if sig != signal.SIGSTOP:
        for _ in range(30):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        _pid_path(name).unlink(missing_ok=True)
    print(f"sent {signal.Signals(sig).name} to {name} pid={pid}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("start", "stop", "kill", "pause", "resume"))
    parser.add_argument("name", choices=tuple(PORTS))
    parser.add_argument("--env", action="append", default=[])
    args = parser.parse_args()
    overrides = dict(item.split("=", 1) for item in args.env)
    if args.command == "start":
        start(args.name, overrides)
    elif args.command == "stop":
        stop(args.name)
    elif args.command == "kill":
        stop(args.name, signal.SIGKILL)
    elif args.command == "pause":
        stop(args.name, signal.SIGSTOP)
    else:
        pid = _pid(args.name)
        if pid is None:
            raise SystemExit(f"no pid for {args.name}")
        os.kill(pid, signal.SIGCONT)
        print(f"sent SIGCONT to {args.name} pid={pid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
