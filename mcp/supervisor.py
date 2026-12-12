"""Fork-only supervisor, entered by the existing run.sh after native setup."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RELAUNCH = 42
NONGRACEFUL = 70
REAP_SECONDS = 12
KILL_REAP_SECONDS = 1


def log(text):
    print(f"[LeapMotor Mate MCP] {text}", flush=True)


def exit_status(code):
    return code if code >= 0 else 128 - code


class Supervisor:
    def __init__(self):
        self.stopping = False
        self.children = {}

    def stop(self, *_):
        self.stopping = True

    def start(self, name, args, env):
        if self.stopping:
            return None
        child = subprocess.Popen([sys.executable, *args], env=env, cwd=ROOT)
        self.children[name] = child
        log(f"{name} started pid={child.pid}")
        return child

    def wait_first(self):
        while not self.stopping:
            for name, child in self.children.items():
                if (code := child.poll()) is not None:
                    return name, exit_status(code)
            time.sleep(0.05)
        return None, 0

    def reap(self):
        deadline = time.monotonic() + REAP_SECONDS
        signalled = set()
        for name, child in self.children.items():
            if child.poll() is None:
                signalled.add(name)
                child.terminate()
        clean = True
        for name, child in self.children.items():
            try:
                code = child.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                clean = False
                log(f"nongraceful timeout role={name} pid={child.pid}")
                child.kill()
                try:
                    code = child.wait(timeout=KILL_REAP_SECONDS)
                except subprocess.TimeoutExpired:
                    log(f"nongraceful reap failed role={name} pid={child.pid}")
                    continue
            if name == "web" and (code < 0 or code == NONGRACEFUL or (name in signalled and code != 0)):
                clean = False
            log(f"{name} reaped pid={child.pid} status={exit_status(code)}")
        self.children.clear()
        return clean

    def cycle(self, demo_active):
        data = Path(os.environ["DB_PATH"]).parent
        web_env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT / "web"), str(ROOT / "mcp" / "src")))}
        poll_env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT / "poller"), str(ROOT / "mcp" / "src")))}
        if demo_active:
            demo_env = {"MATE_DEMO": "1", "DB_PATH": str(data / "demo.db")}
            seed = self.start("demo-seed", [str(ROOT / "poller" / "seed_demo.py")], {**poll_env, **demo_env})
            _, code = self.wait_first()
            if self.stopping or seed is None or code != 0:
                return code if code else (0 if self.stopping else 1)
            self.reap()
            web_env.update(demo_env)
        else:
            prep = self.start("prepare", ["-c", "import mate_api; from runtime_paths import prepare_installation; prepare_installation()"],
                              {**web_env, "PYTHONPATH": str(ROOT / "web")})
            _, code = self.wait_first()
            if self.stopping or prep is None:
                return 0
            self.reap()
            if code:
                log("installation not prepared before start; native services will retry")
            self.start("poller", [str(ROOT / "poller" / "main.py")], poll_env)
        self.start("web", ["-m", "mate_mcp.serve"], web_env)
        _, code = self.wait_first()
        return code

    def run(self, *, demo_active=False):
        while not self.stopping:
            try:
                code = self.cycle(demo_active)
            except OSError:
                log("failed to start a fork service")
                code = NONGRACEFUL
            finally:
                clean = self.reap()
            if not clean:
                return NONGRACEFUL
            if self.stopping:
                return 0
            if code != RELAUNCH:
                return code
            log("relaunch requested after reap")
            data = Path(os.environ["DB_PATH"]).parent
            demo_active = os.environ.get("MATE_DEMO", "") not in ("", "0", "false") or (data / "demo.flag").is_file()
        return 0


def main():
    supervisor = Supervisor()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, supervisor.stop)
    return supervisor.run(demo_active=sys.argv[1:] == ["1"])


if __name__ == "__main__":
    raise SystemExit(main())
