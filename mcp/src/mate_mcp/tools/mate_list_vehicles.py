from datetime import datetime, timezone

from mcp import types

from ..catalog import CATALOG


DEFINITION = types.Tool(
    name="mate_list_vehicles",
    description="List previously verified vehicles from local storage. Membership may have changed since verification.",
    inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
    outputSchema={
        "type": "object",
        "properties": {
            "outcome": {"const": "done"},
            "as_of": {"type": "string", "format": "date-time"},
            "source": {"enum": ["cache", "demo"]},
            "demo": {"type": "boolean"},
            "vehicles": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "vehicle_id": {"type": "string", "pattern": "^v_[a-f0-9]{32}$"},
                        "model": {"type": ["string", "null"]},
                        "membership_verified_at": {"type": "string", "format": "date-time"},
                    },
                    "required": ["vehicle_id", "model", "membership_verified_at"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["outcome", "as_of", "source", "demo", "vehicles"],
        "additionalProperties": False,
    },
    annotations=types.ToolAnnotations(
        readOnlyHint=CATALOG["mate_list_vehicles"].read_only,
        destructiveHint=CATALOG["mate_list_vehicles"].destructive,
        openWorldHint=CATALOG["mate_list_vehicles"].open_world,
    ),
)


def project(rows, source):
    return {"outcome": "done", "as_of": datetime.now(timezone.utc).isoformat(),
            "source": source, "demo": source == "demo", "vehicles": rows}
