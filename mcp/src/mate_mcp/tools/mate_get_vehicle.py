import base64
import io
import re
import zipfile

import capability_profile
import command_client
import db_reader as mate
import demo
from mcp import types
from PIL import Image

from ..native_proof import ReadOnlyBridge
from ..results import Error, ToolError
from .mate_get_overview import definition, read_vehicle


DEFINITION = definition("mate_get_vehicle", "Read model, pack, available features, tyre history or request live signals or a picture.")


def _picture(package):
    try:
        with zipfile.ZipFile(io.BytesIO(package)) as archive:
            with archive.open("android/xxhdpi/carpic_for_tripsum.png") as source:
                image = source.read(1_480_001)
        if len(image) > 1_480_000:
            raise ToolError(Error.INVALID_ARGUMENT)
        with Image.open(io.BytesIO(image), formats=["PNG"]) as png:
            png.verify()
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, SyntaxError):
        raise ToolError(Error.INTEGRATION_UNAVAILABLE) from None
    return {"mime_type": "image/png"}, types.ImageContent(
        type="image", mimeType="image/png", data=base64.b64encode(image).decode("ascii"))


def invoke(app, scope, principal, arguments):
    view = arguments["view"]

    def read(target, status, vehicles):
        if view == "picture":
            return _picture(vehicles.read_provider(target.public_id, ReadOnlyBridge.picture_package))
        if view == "fresh_signals":
            if demo.is_demo():
                return demo.vehicle_status(mate), None
            from main import _parse_vehicle_status

            live = vehicles.read_provider(target.public_id, ReadOnlyBridge.live_readings)
            signals = live.get("signal") or command_client._named_fields_to_signal(live)
            if not isinstance(signals, dict) or not signals:
                raise ToolError(Error.INTEGRATION_UNAVAILABLE)
            return _parse_vehicle_status(signals, target.vin), None
        if view == "tyre_history":
            return {"days": mate.get_tyre_pressure_days(arguments.get("days", 30))}, None
        if view == "pack":
            return {"configured_kwh": mate.get_battery_capacity_kwh(),
                    "reference_kwh": mate.get_soh_reference_kwh(),
                    "measured_kwh": mate.get_battery_health()["latest_capacity_kwh"]}, None
        row, _ = mate.get_vehicle()
        model = (row["car_type"] or "").upper()
        if view == "capabilities":
            return {"shown": {name: capability_profile.is_shown(target.vin, name, car_type=model)
                              for name in capability_profile.FEATURES}}, None
        return {"model": model if re.fullmatch("[A-Z][A-Z0-9-]{0,7}", model) else None,
                "reev": mate.is_reev_car()}, None

    return read_vehicle(app, arguments, read)
