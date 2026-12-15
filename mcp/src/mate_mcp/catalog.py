from dataclasses import dataclass
from types import MappingProxyType


SCOPES = frozenset({"read", "location", "record_text", "edit", "control", "admin"})


@dataclass(frozen=True)
class Tool:
    name: str
    owner: str
    scope: str
    actions: tuple[str, ...]
    read_only: bool
    destructive: bool
    open_world: bool
    implemented: bool


@dataclass(frozen=True)
class Operation:
    tool: Tool
    action: str | None
    scope: str
    confirmation: bool


def _tool(name, owner, scope, actions="", *, destructive=False, open_world=False, implemented=False):
    return Tool(f"mate_{name}", owner, scope, tuple(actions.split()),
                name.startswith(("get_", "list_")), destructive, open_world, implemented)


_TOOLS = (
    _tool("list_vehicles", "01", "read", implemented=True),
    _tool("get_overview", "02", "read", "status live_trip live_charge v2l tyres link polling", implemented=True),
    _tool("get_vehicle", "02", "read", "info pack capabilities tyre_history fresh_signals picture", implemented=True),
    _tool("get_battery", "02", "read", "health parked_drain full_charges", implemented=True),
    _tool("get_trips", "03", "read", "list calendar search detail route similar map", implemented=True),
    _tool("get_charges", "03", "read", "list calendar search detail curve places import_template", implemented=True),
    _tool("get_prices", "03", "read", "config coverage", implemented=True),
    _tool("get_statistics", "04", "read", "summary consumption energy monthly chart since_charge period cumulative rank plugin_consumption", implemented=True),
    _tool("get_report", "04", "read", "month driving", implemented=True),
    _tool("get_events", "04", "read", "search", implemented=True),
    _tool("get_fuel", "04", "read", "summary purchases detected calendar", implemented=True),
    _tool("get_maintenance", "04", "read", "due history tyres", implemented=True),
    _tool("get_schedules", "05", "read", "charge_plan charge_schedule climate_schedule prepare_car ready_automation", implemented=True),
    _tool("get_navigation", "05", "read", "geocode reverse_geocode current_address nearby_chargers", open_world=True, implemented=True),
    _tool("get_wallbox", "05", "read", "status live sessions compare profiles entities", open_world=True, implemented=True),
    _tool("get_settings", "05", "read", "all integrations", implemented=True),
    _tool("get_audit_log", "06", "admin", implemented=True),
    _tool("update_trips", "07", "edit", "metadata merge_preview merge unmerge use_official_energy revert_official_energy calc_elevation lookup_places delete", implemented=True, destructive=True, open_world=True),
    _tool("update_charges", "07", "edit", "metadata add_manual edit_manual fix_times set_type set_cost set_free set_gross_kwh set_solar_kwh set_place relocate relocate_confirm relocate_cancel set_station_name lookup_address merge_preview merge unmerge delete import_csv", implemented=True, destructive=True, open_world=True),
    _tool("update_fuel", "07", "edit", "add edit delete confirm_detected dismiss_detected auto_note", implemented=True, destructive=True, open_world=True),
    _tool("update_maintenance", "07", "edit", "log unlog add_event delete_event add_visit set_tyre_prior_km set_baseline", implemented=True, destructive=True),
    _tool("update_prices", "08", "edit", "set_flat set_mode set_tou_bands set_dynamic_sensor set_custom_kwh_sensor save_charging_place set_home_default set_auto_home", destructive=True, open_world=True, implemented=True),
    _tool("update_wallbox", "08", "edit", "set_connection set_entities set_keywords save_profile load_profile delete_profile test_connection set_enabled", destructive=True, open_world=True, implemented=True),
    _tool("update_settings", "08", "edit", "language currency units timezone poll_cadence trip_defaults outside_temp elevation cloud_import charge_detect capacity retention advanced map_display abrp ntfy ntfy_test mqtt mqtt_test geocoder charger_locator charger_locator_test integration_destination", destructive=True, open_world=True, implemented=True),
    _tool("refresh_vehicle", "09", "read", "refresh boost"),
    _tool("get_command_status", "09", "read", implemented=True),
    _tool("send_command", "10", "control", "lock unlock open_trunk close_trunk find_car ac_on ac_off quick_cool quick_heat quick_vent windshield_defrost battery_preheat open_sunshade close_sunshade unlock_charger steering_heat_on steering_heat_off mirror_heat_on mirror_heat_off", implemented=True, open_world=True),
    _tool("set_climate", "10", "control", "temperature fan recirculation", implemented=True, open_world=True),
    _tool("set_comfort", "10", "control", "seat windows_open windows_close", implemented=True, open_world=True),
    _tool("update_schedules", "11", "control", "charge_limit charge_schedule climate_schedule prepare_car_schedule_add prepare_car_schedule_delete ready_automation ready_automation_windows", destructive=True, implemented=True, open_world=True),
    _tool("prepare_car", "11", "control", "now off", implemented=True, open_world=True),
    _tool("send_destination", "11", "control", implemented=True, open_world=True),
    _tool("set_wallbox_current", "11", "control", implemented=True, open_world=True),
    _tool("export", "12", "read", "trips_csv charges_csv trip_gpx", implemented=True),
    _tool("admin", "12", "admin", "account_link logout set_pin set_web_password backup list_backups restore factory_reset demo_mode missed_charges charger_locator_backfill diagnostics operation_status research_consent research_logbook research_bundle", destructive=True, open_world=True, implemented=True),
)

CATALOG = MappingProxyType({tool.name: tool for tool in _TOOLS})

_ADMIN = frozenset({"update_settings.integration_destination", "update_wallbox.set_connection", "update_wallbox.load_profile"})
_CONFIRM = frozenset({
    "send_command.unlock", "send_command.open_trunk", "send_command.unlock_charger",
    "set_comfort.windows_open", "update_schedules.ready_automation_windows",
    "update_settings.integration_destination", "update_wallbox.set_connection", "update_wallbox.load_profile",
    "update_trips.merge", "update_trips.delete", "update_charges.merge", "update_charges.delete",
    "update_charges.import_csv", "update_settings.cloud_import", "update_fuel.delete",
    "update_maintenance.delete_event", "update_wallbox.delete_profile",
})
_ADMIN_NO_CONFIRM = frozenset({"backup", "list_backups", "diagnostics", "operation_status", "research_logbook"})


def _operations():
    for tool in _TOOLS:
        name = tool.name.removeprefix("mate_")
        for action in tool.actions or (None,):
            operation_id = f"{name}.{action}" if action else name
            scope = "admin" if operation_id in _ADMIN else tool.scope
            confirmation = operation_id in _CONFIRM or (name == "admin" and action not in _ADMIN_NO_CONFIRM)
            yield operation_id, Operation(tool, action, scope, confirmation)


OPERATIONS = MappingProxyType(dict(_operations()))
