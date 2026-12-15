"""One fork web worker, retaining Mate's native browser and listener settings."""
import os
import signal
import sys
from importlib.metadata import PackageNotFoundError, version


def main():
    try:
        import mcp

        if not getattr(mcp, "__file__", None) or version("mcp") != "1.30.0":
            raise ImportError
        from mcp.server.streamable_http_manager import StreamableHTTPSessionManager  # noqa: F401
    except (ImportError, PackageNotFoundError):
        print("Fork web startup requires the pinned MCP SDK (mcp==1.30.0)", file=sys.stderr)
        return 3

    import uvicorn
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from .config import state_dir
    from main import _KEEP_ALIVE_S, _web_listen_host, app  # Initializes Mate’s API runtime.
    from .entry import ForkApp

    from .commands import observe_browser
    import command_client
    from .membership import register_observer

    register_observer()
    command_client.command_observer = observe_browser
    browser = ProxyHeadersMiddleware(app, trusted_hosts=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"))
    application = ForkApp(app, state_dir(), browser_http=browser)

    from .operations import boot
    boot(application.store)

    class ForkServer(uvicorn.Server):
        def handle_exit(self, sig, frame):
            application.begin_shutdown()
            if self.should_exit and sig == signal.SIGINT:
                self.force_exit = True
            self.should_exit = True

        async def shutdown(self, sockets=None):
            await application.drain()
            await super().shutdown(sockets=sockets)

        async def _wait_tasks_to_complete(self):
            complete = False
            try:
                await super()._wait_tasks_to_complete()
                complete = True
            finally:
                if not complete:
                    application.graceful = False

    server = ForkServer(uvicorn.Config(application, host=_web_listen_host(), port=int(os.environ.get("WEB_PORT", 4000)),
                                      workers=1, lifespan="on", proxy_headers=False, access_log=False,
                                      timeout_keep_alive=_KEEP_ALIVE_S, timeout_graceful_shutdown=3))
    server.run()
    if not server.started:
        return 3
    if server.force_exit or not application.graceful or server.lifespan.shutdown_failed:
        return 70
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
