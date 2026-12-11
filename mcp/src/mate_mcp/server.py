import json
from datetime import timedelta

import anyio
import jsonschema
from mcp import types
from mcp.server.lowlevel import Server
from mcp.shared.exceptions import McpError

from .catalog import CATALOG
from .config import require_scope
from .results import Error, Outcome, ToolError
from .tools import mate_list_vehicles
from .vehicles import Vehicles


def result(payload, *, error=False, text=None):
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


class MateServer(Server):
    def __init__(self, app, list_vehicles):
        super().__init__("LeapMotor Mate MCP", "0.1.0")
        self.app = app
        self.list_vehicles = list_vehicles
        self.request_handlers[types.ListToolsRequest] = self._list
        self.request_handlers[types.CallToolRequest] = self._call

    async def _handle_message(self, message, session, lifespan_context, raise_exceptions=False):
        metadata = getattr(message, "message_metadata", None)
        context = getattr(metadata, "request_context", None)
        exchange = context.scope.get("mate_mcp.exchange") if context is not None else None
        if exchange is None:
            return await super()._handle_message(message, session, lifespan_context, raise_exceptions)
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

    async def _list(self, _):
        config, _ = self.app.authorize_context(self.request_context.request.scope)
        tools = list(_PROBES.values()) if config.probe else [mate_list_vehicles.DEFINITION]
        return types.ServerResult(types.ListToolsResult(tools=tools))

    async def _call(self, request):
        context = self.request_context
        scope = context.request.scope
        try:
            config, principal = self.app.authorize_context(scope)
            name = request.params.name
            if config.probe:
                tool = _PROBES.get(name)
                needed = "read"
            elif name == mate_list_vehicles.DEFINITION.name and CATALOG[name].implemented:
                tool, needed = mate_list_vehicles.DEFINITION, CATALOG[name].scope
            else:
                tool, needed = None, "read"
            if tool is None:
                raise ToolError(Error.NOT_FOUND)
            require_scope(config, principal.scopes, needed)
            arguments = request.params.arguments or {}
            if not jsonschema.Draft202012Validator(tool.inputSchema).is_valid(arguments):
                raise ToolError(Error.INVALID_ARGUMENT)
            if config.probe:
                response = await self._probe(name, arguments, context)
            else:
                read = self.list_vehicles or Vehicles(self.app.store).list
                rows, source = await anyio.to_thread.run_sync(read)
                payload = mate_list_vehicles.project(rows, source)
                if not jsonschema.Draft202012Validator(tool.outputSchema).is_valid(payload):
                    raise ToolError(Error.INTEGRATION_UNAVAILABLE)
                response = result(payload)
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
