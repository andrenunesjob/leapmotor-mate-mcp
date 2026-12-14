import json
from datetime import timedelta
from importlib import import_module
from inspect import iscoroutinefunction

import anyio
import jsonschema
from mcp import types
from mcp.server.lowlevel import Server
from mcp.shared.exceptions import McpError

from .catalog import CATALOG, OPERATIONS
from .config import require_scope
from .results import Error, Outcome, ToolError
from .tools import mate_list_vehicles
from .vehicles import Vehicles


def result(payload, *, error=False, text=None):
    if any(key in payload for key in ("cursor", "next_cursor", "confirmation_token")) and not (text and text.strip()):
        raise ToolError(Error.INTEGRATION_UNAVAILABLE)
    return types.CallToolResult(isError=error, structuredContent=payload,
                                content=[types.TextContent(type="text", text=text or json.dumps(payload))])


def _definition(name, output, properties=None):
    props = properties or {}
    return types.Tool(name=name, description="Isolated demo connector probe.",
                      inputSchema={"type": "object", "properties": props, "required": list(props), "additionalProperties": False},
                      outputSchema={"type": "object", "properties": output, "required": list(output), "additionalProperties": False},
                      annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))


_PROBES = {
    "probe_size": _definition("probe_size", {"text": {"type": "string"}},
                              {"size": {"type": "integer", "minimum": 0, "maximum": 2_000_000}}),
    "probe_export": _definition("probe_export", {"mime_type": {"const": "text/csv"}}),
    "probe_secret": _definition("probe_secret", {"length": {"type": "integer"}},
                                {"secret": {"type": "string", "maxLength": 4096}}),
    "probe_confirm": _definition("probe_confirm", {"outcome": {"enum": ["done", "cancelled"]}}),
    **{f"probe_dummy_{i:02d}": _definition(f"probe_dummy_{i:02d}", {"text": {"const": "probe"}}) for i in range(1, 32)},
}


class Adapter:
    """Bind one implemented catalog tool to its schemas and a single execution path."""

    def __init__(self, tool, list_vehicles):
        module = import_module(f".tools.{tool.name}", __package__)
        self.definition = getattr(module, "DEFINITION", None)
        if not isinstance(self.definition, types.Tool) or self.definition.name != tool.name:
            raise ValueError(f"Missing or mismatched definition for {tool.name}")
        self.inputs = jsonschema.Draft202012Validator(self.definition.inputSchema)
        self.outputs = jsonschema.Draft202012Validator(self.definition.outputSchema)
        self.tool = tool
        self.unavailable_actions = frozenset(getattr(module, "UNAVAILABLE_ACTIONS", ()))
        if self.unavailable_actions.intersection(tool.actions):
            raise ValueError(f"Conflicting actions for {tool.name}")
        self.available = getattr(module, "available", None)
        self.invoke = list_vehicles if module is mate_list_vehicles else getattr(module, "invoke", None)
        self.invoke_async = getattr(module, "invoke_async", None)
        if (self.invoke is None) == (self.invoke_async is None) or (
            self.invoke is not None and (not callable(self.invoke) or iscoroutinefunction(self.invoke))
        ) or (self.invoke_async is not None and not iscoroutinefunction(self.invoke_async)):
            raise ValueError(f"Expected one handler for {tool.name}")
        self.operations = {op.action: (key, op) for key, op in OPERATIONS.items() if op.tool.name == tool.name}

    def visible(self, config, principal):
        return any(op.scope in principal.scopes and (config.control_enabled or op.scope not in {"control", "admin"})
                   for _, op in self.operations.values()) and self.enabled(config, principal)

    def enabled(self, config, principal):
        return self.available is None or self.available(config, principal)

    async def call(self, app, context, config, principal, arguments):
        selectors = [arguments[key] for key in ("action", "view") if key in arguments]
        if len(selectors) > 1 or (selectors and not isinstance(selectors[0], str)):
            raise ToolError(Error.INVALID_ARGUMENT)
        operation = self.operations.get(selectors[0] if selectors else None)
        if operation is None:
            if arguments.get("action") in self.unavailable_actions:
                require_scope(config, principal.scopes, self.tool.scope)
                raise ToolError(Error.UNSUPPORTED_CAPABILITY)
            raise ToolError(Error.INVALID_ARGUMENT)
        key, op = operation
        require_scope(config, principal.scopes, op.scope)
        if not self.enabled(config, principal):
            raise ToolError(Error.NOT_FOUND)
        if not self.inputs.is_valid(arguments):
            raise ToolError(Error.INVALID_ARGUMENT)
        if self.invoke_async is not None:
            response = await self.invoke_async(app, context, principal, arguments)
        else:
            # Synchronous reads have no way to ask for consent. Fail closed on an override.
            if config.confirm.get(key, op.confirmation):
                raise ToolError(Error.FORBIDDEN)
            payload, fallback = await anyio.to_thread.run_sync(
                self.invoke, app, context.request.scope, principal, arguments)
            if isinstance(fallback, (types.ImageContent, types.EmbeddedResource)):
                response = types.CallToolResult(content=[fallback], structuredContent=payload)
            else:
                response = result(payload, text=fallback)
        if not response.isError and not self.outputs.is_valid(response.structuredContent):
            raise ToolError(Error.INTEGRATION_UNAVAILABLE)
        return response


class MateServer(Server):
    def __init__(self, app, list_vehicles):
        super().__init__("LeapMotor Mate MCP", "0.1.0")
        self.app = app
        self.list_vehicles = list_vehicles
        self.adapters = {}
        for name, tool in CATALOG.items():
            if tool.implemented:
                if name != tool.name or tool.name in self.adapters:
                    raise ValueError(f"Invalid catalog entry for {name}")
                self.adapters[name] = Adapter(tool, self._list_vehicles)
        self.request_handlers[types.ListToolsRequest] = self._list
        self.request_handlers[types.CallToolRequest] = self._call

    async def _handle_message(self, message, session, lifespan_context, raise_exceptions=False):
        metadata = getattr(message, "message_metadata", None)
        context = getattr(metadata, "request_context", None)
        exchange = context.scope.get("mate_mcp.exchange") if context is not None else None
        if exchange is None:
            return await super()._handle_message(message, session, lifespan_context, raise_exceptions)
        if exchange.start_gate is not None:
            exchange.start_gate.bind(message)
        exchange.running = True
        try:
            with anyio.CancelScope() as cancel:
                exchange.cancel = cancel
                if not exchange.http_open:
                    cancel.cancel()
                return await super()._handle_message(message, session, lifespan_context, raise_exceptions)
        finally:
            exchange.cancel = None
            exchange.worker_finished = True
            self.app.worker_finished(context.scope)

    def _list_vehicles(self, app, scope, principal, arguments):
        read = self.list_vehicles or Vehicles(app.store).list
        return mate_list_vehicles.project(*read()), None

    async def _list(self, _):
        config, principal = self.app.authorize_context(self.request_context.request.scope)
        tools = list(_PROBES.values()) if config.probe else [
            adapter.definition for adapter in self.adapters.values() if adapter.visible(config, principal)
        ]
        return types.ServerResult(types.ListToolsResult(tools=tools))

    async def _call(self, request):
        context = self.request_context
        try:
            config, principal = self.app.authorize_context(context.request.scope)
            name = request.params.name
            arguments = request.params.arguments or {}
            if config.probe:
                tool = _PROBES.get(name)
                if tool is None:
                    raise ToolError(Error.NOT_FOUND)
                require_scope(config, principal.scopes, "read")
                if not jsonschema.Draft202012Validator(tool.inputSchema).is_valid(arguments):
                    raise ToolError(Error.INVALID_ARGUMENT)
                response = await self._probe(name, arguments, context)
            else:
                adapter = self.adapters.get(name)
                if adapter is None:
                    raise ToolError(Error.NOT_FOUND)
                response = await adapter.call(self.app, context, config, principal, arguments)
        except ToolError as error:
            response = result(error.details, error=True)
        except Exception:
            response = result({"code": Error.INTEGRATION_UNAVAILABLE.value}, error=True)
        return types.ServerResult(response)

    async def _probe(self, name, args, context):
        if name == "probe_size":
            return result({"text": "x" * args["size"]}, text="Synthetic size probe")
        if name == "probe_secret":
            return result({"length": len(args["secret"])})
        if name == "probe_export":
            resource = types.TextResourceContents(uri="file:///mate-probe.csv", mimeType="text/csv",
                                                  text="model,value\nsynthetic,1\n")
            return types.CallToolResult(content=[types.EmbeddedResource(type="resource", resource=resource)],
                                        structuredContent={"mime_type": "text/csv"})
        if name != "probe_confirm":
            return result({"text": "probe"})
        if not context.session.check_client_capability(types.ClientCapabilities(elicitation=types.ElicitationCapability())):
            return result({"outcome": Outcome.CANCELLED.value})
        scope = context.request.scope
        self.app.reserve_elicitation(scope)
        try:
            response = await context.session.send_request(
                types.ServerRequest(types.ElicitRequest(params=types.ElicitRequestFormParams(
                    message="Accept the synthetic connector probe?",
                    requestedSchema={"type": "object", "properties": {}},
                ))),
                types.ElicitResult,
                request_read_timeout_seconds=timedelta(seconds=30),
                metadata=self.app.elicitation_metadata(context.request_id),
            )
            return result({"outcome": (Outcome.DONE if response.action == "accept" else Outcome.CANCELLED).value})
        except McpError:
            return result({"outcome": Outcome.CANCELLED.value})
        finally:
            self.app.release_elicitation(scope)
