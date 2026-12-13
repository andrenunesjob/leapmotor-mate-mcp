import db_reader as mate

from .mate_get_overview import definition, read_vehicle, select


DEFINITION = definition("mate_get_battery", "Read Mate's pack health estimates, parked drain or last full charge.")


def invoke(app, scope, principal, arguments):
    def read(target, status, vehicles):
        if arguments["view"] == "health":
            return mate.get_battery_health(), None
        if arguments["view"] == "parked_drain":
            return mate.get_vampire_drain(
                min_drop_pct=float(mate.get_setting("vampire_min_drop_pct", "0.2") or 0.2),
                min_hours=float(mate.get_setting("vampire_min_hours", "1") or 1)), None
        fields = "id started_at ended_at days_ago start_soc end_soc energy_added_kwh"
        if "location" in principal.scopes:
            fields += " place"
        return select(mate.get_last_full_charge(), fields), None

    return read_vehicle(app, arguments, read)
