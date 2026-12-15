"""ASGI boundary for the fork. The browser app never sees an MCP transport request."""
import asyncio
import hmac
import json
import logging
import time
from contextlib import asynccontextmanager

import anyio
import demo
from mcp import types
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.shared.message import ServerMessageMetadata
from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response

from .admission import Budget, Exchange, Session, post_key
from .auth import origin_allowed, request_credential, route_permits, source_address
from . import confirm
from .audit import audit_auth_failure
from .cloudflare import Access
from .config import ConfigLoader
from .results import Error, ToolError
from .server import MateServer, result
from .store import Store
from .tokens import authenticate_digest


log = logging.getLogger("uvicorn.error")
_BODY_LIMIT = 128 * 1024
_CSV_LIMIT = 1_000_000
# Each CSV byte can occupy up to six bytes in a JSON Unicode escape.
_IMPORT_BODY_LIMIT = _BODY_LIMIT + 6 * _CSV_LIMIT
_SESSION_LIMIT = 256
_SESSION_IDLE = 1800
_HANDSHAKE_IDLE = 30
STREAM_DRAIN_SECONDS = 3
SDK_STOP_SECONDS = 3


class ProtocolError(Exception):
    def __init__(self, status=400):
        self.status = status


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate key")
        obj[key] = value
    return obj


def _bad_constant(_):
    raise ValueError("non-JSON number")


def _once(headers, name):
    values = headers.getlist(name)
    if len(values) > 1:
        raise ProtocolError()
    return values[0] if values else None


def _charge_import(raw):
    if not isinstance(raw, dict) or raw.get("method") != "tools/call":
        return False
    params = raw.get("params")
    if not isinstance(params, dict) or params.get("name") != "mate_update_charges":
        return False
    args = params.get("arguments")
    if not isinstance(args, dict) or args.get("action") != "import_csv":
        return False
    csv = args.get("csv")
    return isinstance(csv, str) and len(csv.encode("utf-8")) <= _CSV_LIMIT


async def _body(scope, receive):
    limit = _IMPORT_BODY_LIMIT if "edit" in scope["mate_mcp.credential"].principal.scopes else _BODY_LIMIT
    buf = bytearray()
    try:
        with anyio.fail_after(10):
            async for data in Request(scope, receive).stream():
                if len(buf) + len(data) > limit:
                    raise ProtocolError(413)
                buf.extend(data)
        raw = json.loads(buf, object_pairs_hook=_unique_object, parse_constant=_bad_constant)
        if len(buf) > _BODY_LIMIT and not _charge_import(raw):
            raise ProtocolError(413)
        message = types.JSONRPCMessage.model_validate(raw).root
        if isinstance(message, types.JSONRPCRequest):
            # Both raw input and the Pydantic-normalized ID must be in the same
            # namespace before the exact body is admitted to the pinned SDK.
            if post_key(raw.get("id")) != post_key(message.id):
                raise ValueError
        if isinstance(message, types.JSONRPCNotification) and message.method == "notifications/cancelled":
            post_key((message.params or {}).get("requestId"))
        return message, bytes(buf)
    except TimeoutError:
        raise ProtocolError(408) from None
    except (ValueError, ClientDisconnect, RecursionError):
        raise ProtocolError() from None


class SDKManager(StreamableHTTPSessionManager):
    async def close_session(self, session_id):
        # The pinned SDK's normal DELETE/idle cleanup uses these same hooks.
        transport = self._server_instances.get(session_id)
        if transport is not None:
            await transport.terminate()
            await self._discard_session(session_id, transport)


class ForkApp:
    def __init__(self, web, directory, *, browser_http=None, auth_hooks=(), list_vehicles=None):
        self.confirmation = confirm
        self.loader = ConfigLoader(directory, observe=confirm.RuleGenerations().observe)
        self._store = None
        self.access = Access()
        self.auth_hooks = (self.access, *auth_hooks)
        self.browser_http = browser_http or web
        self.web = web
        self.lifespan = Starlette(lifespan=self._lifespan)
        self.server = MateServer(self, list_vehicles)
        self.manager = SDKManager(self.server, max_sessions=_SESSION_LIMIT, session_idle_timeout=_SESSION_IDLE,
                                  max_request_body_size=_IMPORT_BODY_LIMIT)
        self.sessions = {}
        self.budgets = {}
        self.active = set()
        self.shutdown_started = False
        self.graceful = True
        self._sdk_ready = asyncio.Event()
        self._sdk_exit = asyncio.Event()
        self._drained = asyncio.Event()
        self._drained.set()
        self._drain_timed_out = False

    @property
    def store(self):
        if self._store is None:
            self._store = Store(self.loader.path.parent)
        return self._store

    async def _sdk(self):
        async with self.manager.run():
            self._sdk_ready.set()
            await self._sdk_exit.wait()
        log.info("MCP SDK cleanup completed")

    @asynccontextmanager
    async def _lifespan(self, _):
        async with self.web.router.lifespan_context(self.web) as state:
            task = asyncio.create_task(self._sdk())
            ready = asyncio.create_task(self._sdk_ready.wait())
            try:
                done, _ = await asyncio.wait({task, ready}, return_when=asyncio.FIRST_COMPLETED)
                if task in done:
                    await task
                    raise RuntimeError("MCP SDK stopped during startup")
                yield state
            finally:
                ready.cancel()
                await self.drain()
                for session in tuple(self.sessions.values()):
                    session.release()
                self.sessions.clear()
                self._sdk_exit.set()
                done, _ = await asyncio.wait({task}, timeout=SDK_STOP_SECONDS)
                if task not in done:
                    self.graceful = False
                    task.cancel()
                    raise RuntimeError("MCP SDK cleanup timed out")
                await task

    def begin_shutdown(self):
        self.shutdown_started = True
        for session in tuple(self.sessions.values()):
            for exchange in tuple(session.exchanges.values()):
                exchange.prevent_start()
        for cancel in tuple(self.active):
            cancel.cancel()

    async def drain(self):
        self.begin_shutdown()
        if self._drained.is_set() or self._drain_timed_out:
            return
        with anyio.move_on_after(STREAM_DRAIN_SECONDS) as limit:
            await self._drained.wait()
        if limit.cancelled_caught:
            self._drain_timed_out = True
            self.graceful = False
            log.error("MCP request cleanup timed out")

    def _policy(self, headers, peer):
        config = self.loader.read()
        if (not config.enabled or (config.probe and not demo.is_demo())):
            raise ProtocolError(404)
        if not origin_allowed(config, headers):
            raise ProtocolError(403)
        source = source_address(config, headers, peer)
        if any(not hook(config, headers, source) for hook in self.auth_hooks):
            raise ProtocolError(403)
        return config

    def authorize_context(self, scope, *, db=None):
        if self.shutdown_started:
            raise ToolError(Error.FORBIDDEN)
        try:
            config = self._policy(Headers(scope=scope), scope.get("client"))
        except ProtocolError:
            raise ToolError(Error.FORBIDDEN) from None
        credential = scope["mate_mcp.credential"]
        principal = authenticate_digest(self.store, credential.digest, db=db)
        if principal is None or not route_permits(config, principal):
            raise ToolError(Error.FORBIDDEN)
        return config, principal

    def reserve_elicitation(self, scope):
        config, _ = self.authorize_context(scope)
        session, exchange = scope["mate_mcp.session"], scope["mate_mcp.exchange"]
        exchange.elicitation_slot = session.budget.reserve(config.requests_per_minute, now=time.monotonic())

    @staticmethod
    def elicitation_metadata(request_id):
        return ServerMessageMetadata(related_request_id=request_id)

    @staticmethod
    def release_elicitation(scope):
        session, exchange = scope["mate_mcp.session"], scope["mate_mcp.exchange"]
        session.budget.release(exchange.elicitation_slot)
        exchange.elicitation_slot = exchange.elicitation_id = None

    @staticmethod
    def worker_finished(scope):
        session, exchange = scope.get("mate_mcp.session"), scope.get("mate_mcp.exchange")
        if session is not None and not exchange.http_open:
            session.release_exchange(exchange)

    async def _close(self, session):
        self.sessions.pop(session.id, None)
        session.release()
        with anyio.move_on_after(1, shield=True) as limit:
            await self.manager.close_session(session.id)
        if limit.cancelled_caught:
            self.graceful = False

    async def _sweep(self, now):
        for session in tuple(self.sessions.values()):
            if not session.get_open and not session.exchanges and session.expiries <= now:
                await self._close(session)
        window = int(now // 60)
        self.budgets = {key: budget for key, budget in self.budgets.items() if budget.window == window or budget.held
                        or any(session.budget is budget for session in self.sessions.values())}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.lifespan(scope, receive, send)
            return
        if (scope.get("path") != "/mcp" or scope.get("raw_path", b"/mcp") != b"/mcp"
                or scope.get("root_path")):
            await self.browser_http(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        scope = dict(scope)
        started = complete = False

        async def send_response(event):
            nonlocal started, complete
            if event["type"] == "http.response.start":
                started = True
            elif event["type"] == "http.response.body" and not event.get("more_body", False):
                complete = True
            await send(event)

        try:
            if self.shutdown_started:
                raise ProtocolError(503)
            headers = Headers(scope=scope)
            initial = self.loader.read()
            if initial.enabled and initial.route == "cloudflare" and origin_allowed(initial, headers):
                await self.access.prepare(initial, headers)
            try:
                config = self._policy(headers, scope.get("client"))
            except ProtocolError as error:
                if error.status == 403 and initial.route == "cloudflare":
                    audit_auth_failure(self.store, source_address(initial, headers, scope.get("client")), access=True)
                raise
            credential = request_credential(self.store, config, headers, scope.get("client"))
            if credential is None:
                raise ProtocolError(401)
            scope["mate_mcp.credential"] = credential
            with anyio.CancelScope() as cancel:
                self.active.add(cancel)
                self._drained.clear()
                try:
                    await self._request(scope, receive, send_response, headers, cancel)
                finally:
                    self.active.discard(cancel)
                    if not self.active:
                        self._drained.set()
            if cancel.cancelled_caught and not complete:
                with anyio.move_on_after(0.5, shield=True):
                    if started:
                        await send({"type": "http.response.body", "body": b"", "more_body": False})
                    else:
                        await Response(status_code=503)(scope, receive, send)
        except ProtocolError as error:
            headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else None
            await Response(status_code=error.status, headers=headers)(scope, receive, send)

    async def _request(self, scope, receive, send, headers, cancel):
        method = scope["method"]
        if method not in {"POST", "GET", "DELETE"}:
            raise ProtocolError(405)
        credential = scope["mate_mcp.credential"]
        session_id = _once(headers, "mcp-session-id")
        version = _once(headers, "mcp-protocol-version")
        body = None
        wire = None
        if method == "POST":
            if (_once(headers, "content-type") or "").split(";", 1)[0].strip().lower() != "application/json":
                raise ProtocolError(415)
            body, wire = await _body(scope, receive)
        now = time.monotonic()
        await self._sweep(now)
        # Body collection can yield. Policy and credentials are current at actual SDK admission.
        if self.shutdown_started:
            raise ProtocolError(503)
        config = self._policy(headers, scope.get("client"))
        current = authenticate_digest(self.store, credential.digest)
        if current is None or not route_permits(config, current):
            request_credential(self.store, config, headers, scope.get("client"))
            raise ProtocolError(401)
        initializing = isinstance(body, types.JSONRPCRequest) and body.method == "initialize"
        session = None
        opening_slot = None
        exchange = None
        budget = self.budgets.setdefault(credential.principal.id, Budget(now=now))
        try:
            if initializing:
                if session_id is not None:
                    raise ProtocolError()
                opening_slot = budget.open_session(config.requests_per_minute, now=now)
                exchange = Exchange(post_key(body.id), body.method)
            else:
                session = self.sessions.get(session_id)
                if session is None or not hmac.compare_digest(session.digest, credential.digest):
                    raise ProtocolError(404)
                if (version or "2025-03-26") != session.version:
                    raise ProtocolError()
                exchange = self._admit(session, body, method, config.requests_per_minute, now)
                session.expiries = now + _SESSION_IDLE
        except ToolError as error:
            if error.details["code"] != Error.RATE_LIMITED:
                raise
            if isinstance(body, types.JSONRPCRequest) and body.method == "tools/call":
                denial = result(error.details, error=True).model_dump(mode="json", exclude_none=True)
                response = JSONResponse({"jsonrpc": "2.0", "id": body.id, "result": denial})
            else:
                response = Response(status_code=429, headers={"Retry-After": str(error.details["retry_in"])})
            await response(scope, receive, send)
            return

        if self.confirmation is not None and exchange is not None and exchange.method == "tools/call":
            exchange.start_gate = self.confirmation.StartGate()
        if isinstance(body, types.JSONRPCNotification) and body.method == "notifications/cancelled":
            pending = session.exchanges.get(post_key(body.params["requestId"]))
            if pending is not None:
                pending.prevent_start()
        scope["mate_mcp.session"] = session
        scope["mate_mcp.exchange"] = exchange
        # SDK stream handling has no use for the bearer after admission.
        scope["headers"] = [(k, v) for k, v in scope["headers"] if k.lower() != b"authorization"]
        sdk_id = None
        status = None
        handshake_accepted = False

        async def receive_checked():
            nonlocal wire
            if wire is not None:
                payload, wire = wire, None
                return {"type": "http.request", "body": payload, "more_body": False}
            event = await receive()
            if event["type"] == "http.disconnect" and exchange is not None:
                exchange.prevent_start()
            return event

        async def send_checked(event):
            nonlocal sdk_id, status, handshake_accepted
            delivered = False
            try:
                self.authorize_context(scope)
            except ToolError:
                if exchange is not None:
                    exchange.prevent_start()
                cancel.cancel()
                await anyio.lowlevel.checkpoint()
            if event["type"] == "http.response.start":
                status = event["status"]
                sdk_id = Headers(raw=event.get("headers", [])).get("mcp-session-id")
                if session is not None and status == 202 and isinstance(body, types.JSONRPCNotification):
                    if body.method == "notifications/initialized":
                        session.initialized = True
            elif event["type"] == "http.response.body" and status == 200 and exchange is not None:
                for line in event.get("body", b"").splitlines():
                    if not line.startswith(b"data: "):
                        continue
                    frame = json.loads(line[6:])
                    if "method" not in frame and type(frame.get("id")) in (int, str):
                        exchange.response_seen = str(frame["id"]) == exchange.key
                        if exchange.response_seen and isinstance(frame.get("result"), dict):
                            delivered = not frame["result"].get("isError", False)
                        if initializing and exchange.response_seen and sdk_id:
                            negotiated = frame.get("result", {}).get("protocolVersion")
                            if negotiated in SUPPORTED_PROTOCOL_VERSIONS:
                                capabilities = (body.params or {}).get("capabilities")
                                self.sessions[sdk_id] = Session(
                                    sdk_id, credential.digest, negotiated, budget, opening_slot,
                                    confirmation_mode=(self.confirmation.mode_for(negotiated, capabilities)
                                                       if self.confirmation is not None else "deny"),
                                    expiries=time.monotonic() + _HANDSHAKE_IDLE,
                                )
                                handshake_accepted = True
                    elif frame.get("method") == "elicitation/create" and exchange.elicitation_slot is not None:
                        if type(frame.get("id")) is int:
                            exchange.elicitation_id = frame["id"]
            await send(event)
            if delivered and exchange.after_response is not None:
                callback, exchange.after_response = exchange.after_response, None
                callback()

        async def watch_policy():
            while True:
                await anyio.sleep(0.25)
                try:
                    self.authorize_context(scope)
                except ToolError:
                    if exchange is not None:
                        exchange.prevent_start()
                    cancel.cancel()
                    return

        try:
            async with anyio.create_task_group() as tg:
                tg.start_soon(watch_policy)
                try:
                    await self.manager.handle_request(scope, receive_checked, send_checked)
                finally:
                    tg.cancel_scope.cancel()
        finally:
            if initializing and not handshake_accepted:
                budget.release(opening_slot)
                if sdk_id:
                    with anyio.move_on_after(1, shield=True):
                        await self.manager.close_session(sdk_id)
            if session is not None:
                if method == "GET":
                    session.get_open = False
                    session.expiries = time.monotonic() + _SESSION_IDLE
                if method == "DELETE" or (exchange is not None and status == 200 and not exchange.response_seen):
                    # No final frame means SDK work may still be queued. Close the
                    # session rather than re-admitting the same key against that work.
                    await self._close(session)
                if exchange is not None:
                    exchange.prevent_start()
                    exchange.http_open = False
                    if not exchange.running or exchange.worker_finished:
                        session.release_exchange(exchange)

    @staticmethod
    def _admit(session, body, method, limit, now):
        if isinstance(body, types.JSONRPCNotification) and body.method == "notifications/initialized":
            if session.initialized or session.initialized_slot is None:
                raise ProtocolError()
            session.budget.use(session.initialized_slot, limit, now=now)
            session.initialized_slot = None
            return None
        if not session.initialized and method != "DELETE":
            raise ProtocolError()
        if isinstance(body, (types.JSONRPCResponse, types.JSONRPCError)):
            parent = next((e for e in session.exchanges.values()
                           if e.http_open and e.elicitation_id is not None and type(body.id) is int
                           and e.elicitation_id == body.id and e.elicitation_slot is not None), None)
            if parent is None:
                raise ProtocolError()
            session.budget.use(parent.elicitation_slot, limit, now=now)
            parent.elicitation_id = parent.elicitation_slot = None
            return None
        if isinstance(body, types.JSONRPCRequest):
            key = post_key(body.id)
            if key in session.exchanges:
                raise ProtocolError(409)
            session.budget.charge(limit, now=now)
            exchange = Exchange(key, body.method)
            session.exchanges[key] = exchange
            return exchange
        if method == "GET" and session.get_open:
            raise ProtocolError(409)
        session.budget.charge(limit, now=now)
        if method == "GET":
            session.get_open = True
        return None
