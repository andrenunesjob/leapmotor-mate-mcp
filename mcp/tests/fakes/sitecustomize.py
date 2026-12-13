"""Offline process fixture. Mounted into site-packages only for acceptance tests."""
import ipaddress
import os
import signal
import sys
import threading
import time
from pathlib import Path


root = os.environ.get("MATE_TEST_FIXTURE_ROOT")
if root:
    def local_sockets(event, args):
        if event not in ("socket.connect", "socket.sendto"):
            return
        address = args[1]
        if isinstance(address, str):  # UNIX domain
            return
        try:
            if ipaddress.ip_address(address[0]).is_loopback:
                return
        except (ValueError, TypeError, IndexError):
            pass
        raise PermissionError("test process may use only loopback sockets")

    sys.addaudithook(local_sockets)
    sys.path.insert(0, root)
    try:
        import no_internet  # noqa: F401
    except Exception:
        print("offline fixture could not install the DNS guard", file=sys.stderr, flush=True)
        os._exit(78)
    print(f"fixture-ready pid={os.getpid()}", file=sys.stderr, flush=True)

    script = Path(sys.argv[0])
    controls = os.environ.get("MATE_TEST_PROCESS_CONTROLS")
    if os.environ.get("MATE_TEST_IMAGE_FIXTURES") == "1":
        role = Path(os.environ.get("PYTHONPATH", "").split(os.pathsep, 1)[0]).name
        if role in {"web", "poller"} and script.name not in {"seed_demo.py", "-c"}:
            try:
                from providers import install_image_providers
                install_image_providers(role, Path(controls))
            except Exception as error:
                print(f"offline {role} fixture could not install: {error}", file=sys.stderr, flush=True)
                os._exit(78)
            print(f"fixture-providers role={role} pid={os.getpid()}", file=sys.stderr, flush=True)
    sys.path.remove(root)

    native_poller = script.name == "main.py" and script.parent.name == "poller"
    if controls and (native_poller or sys.orig_argv[-2:] == ["-m", "mate_mcp.poller"]):
        def stop_poller():
            path = Path(controls) / "poller-exit"
            while True:
                try:
                    mode = path.read_text().strip()
                    path.unlink()
                except FileNotFoundError:
                    time.sleep(0.025)
                    continue
                if mode == "concurrent-stop":
                    os.kill(os.getppid(), signal.SIGTERM)
                print(f"fixture-poller-42 pid={os.getpid()}", flush=True)
                os._exit(42)

        threading.Thread(target=stop_poller, daemon=True).start()
