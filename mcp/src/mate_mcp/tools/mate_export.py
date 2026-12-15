"""Embedded CSV and GPX over the same vehicle-scoped history snapshot as the read tools."""
import csv
from io import StringIO
from datetime import datetime, timezone
import math
import sqlite3
from xml.sax.saxutils import escape

import db_reader as mate
import jsonschema
from mcp import types

from ..results import Error, ToolError
from ..vehicles import Vehicles
from . import mate_get_charges as charges, mate_get_trips as trips
from .mate_get_prices import Budget, Read, DATES, ID, VEHICLE, MAX_BYTES, limit_error, obj, utc


FORMATS = {"trips_csv": "text/csv", "charges_csv": "text/csv", "trip_gpx": "application/gpx+xml"}
DEFINITION = types.Tool(
    name="mate_export", description="Export CSV for local dates (date_to exclusive) or GPX for one trip. "
    "Set plain_text for clients without embedded file support. Maximum 2,000,000 bytes.",
    annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
    inputSchema={"type": "object", "properties": {"action": {"enum": list(FORMATS)}}, "oneOf": [
        obj({**VEHICLE, "action": {"const": action}, "plain_text": {"type": "boolean"},
             **({"trip_id": ID} if action == "trip_gpx" else DATES)},
            ["vehicle_id", "action"] + (["trip_id"] if action == "trip_gpx" else []))
        for action in FORMATS]},
    outputSchema=obj({"outcome": {"const": "done"}, **VEHICLE, "mime_type": {"enum": sorted(set(FORMATS.values()))},
                      "filename": {"type": "string"}, "size": {"type": "integer"},
                      "as_of": {"type": "string"}, "source": {"const": "sqlite"},
                      "freshness": {"const": "stored"}, "timezone": {"type": "string"}}))


class File(StringIO):
    size = 0

    def write(self, text):
        self.size += len(text.encode("utf-8"))
        if self.size > MAX_BYTES:
            raise limit_error()
        return super().write(text)


def write_csv(req, file, trip):
    from main import _csv_safe

    if trip:
        pairs = list(req.groups("trips"))
        rows = trips.TripInputs(req, pairs).cards() if pairs else []
        project = trips.trip_card
    else:
        rows = [mate._charge_group_stats(*pair) for pair in req.groups("charges", undated=not (req.lo or req.hi))]
        project = charges.charge_card
    charges.labels(req, rows, trip=trip)
    columns = list(trips.BASE if trip else charges.CARD)
    if req.location:
        columns.extend(trips.LOCATION if trip else charges.SITE)
    if req.notes:
        columns.extend(trips.NOTES if trip else ["note"])
    skip = {"pieces", "additional_segment_notes"}
    if not req.location:
        skip.add("location_type")
    fields = [key for key in columns if key not in skip] + ["currency", "units"]
    writer = csv.DictWriter(file, fieldnames=fields)
    writer.writeheader()
    for row in rows:
        card = project(req, row)
        card.update(currency=req.payload["currency"], units=req.payload["units"])
        writer.writerow({key: _csv_safe(card[key]) for key in fields})


def write_gpx(req, file):
    root, children = req.one("trips", req.args["trip_id"])
    ids = [row["id"] for row in (root, *children)]
    marks = ",".join("?" for _ in ids)
    file.write('<?xml version="1.0" encoding="UTF-8"?><gpx version="1.1" creator="Leapmotor Mate" '
               'xmlns="http://www.topografix.com/GPX/1/1"><trk><name>Leapmotor trip '
               + str(root["id"]) + '</name><trkseg>')
    for point in req.db.execute(f"""SELECT recorded_at, latitude, longitude, speed_kmh FROM trip_positions
            WHERE trip_id IN ({marks}) AND latitude IS NOT NULL AND longitude IS NOT NULL ORDER BY recorded_at,id""", ids):
        req.budget.visit()
        lat, lon, speed = point["latitude"], point["longitude"], point["speed_kmh"]
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (lat, lon)):
            continue
        file.write(f'<trkpt lat="{lat}" lon="{lon}">')
        stamp = utc(point["recorded_at"])
        if stamp:
            file.write(f"<time>{escape(stamp)}</time>")
        if isinstance(speed, (int, float)) and math.isfinite(speed):
            file.write(f"<extensions><speed>{speed}</speed></extensions>")
        file.write("</trkpt>")
    file.write("</trkseg></trk></gpx>")


def invoke(app, scope, principal, arguments):
    action = arguments["action"]
    if action == "trip_gpx" and "location" not in principal.scopes:
        raise ToolError(Error.FORBIDDEN)
    if (arguments.get("date_from", "") >= arguments.get("date_to", "9999-12-31") or
            not jsonschema.Draft202012Validator(DEFINITION.inputSchema,
                format_checker=jsonschema.FormatChecker()).is_valid(arguments)):
        raise ToolError(Error.INVALID_ARGUMENT)
    file = File()

    def read(target):
        budget = Budget()
        try:
            with mate.history_snapshot(budget) as db:
                req = Read(db, budget, principal, target, dict(arguments, view="list"))
                if action == "trip_gpx":
                    write_gpx(req, file)
                else:
                    write_csv(req, file, action == "trips_csv")
        except sqlite3.Error:
            raise (limit_error() if budget.exhausted else ToolError(Error.NOT_READY)) from None

    Vehicles(app.store).with_local(arguments["vehicle_id"], read)
    name = action.replace("_", ".")
    meta = dict(outcome="done", filename=name, mime_type=FORMATS[action], size=file.size,
                as_of=datetime.now(timezone.utc).isoformat(), source="sqlite", freshness="stored", timezone=mate.display_tz_name(),
                vehicle_id=arguments["vehicle_id"])
    if arguments.get("plain_text") and file.size:
        return meta, file.getvalue()
    return meta, types.EmbeddedResource(type="resource", resource=types.TextResourceContents(
        uri="mate-export://local/" + name, mimeType=FORMATS[action], text=file.getvalue()))
