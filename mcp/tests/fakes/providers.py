"""Scripted provider boundaries for synthetic Mate tests."""
from collections import deque
from copy import deepcopy


class CloudReceipts:
    def __init__(self, *outcomes):
        self.outcomes = deque(outcomes)
        self.vins = []
        self.last_new_command_receipt = None

    def invoke(self, vin):
        from leapmotor_cloud.b10_commands import CommandReceipt

        self.vins.append(vin)
        outcome = self.outcomes.popleft()
        if isinstance(outcome, Exception):
            raise outcome
        self.last_new_command_receipt = None if outcome is None else CommandReceipt(outcome, api_code=40)


class HomeAssistant:
    def __init__(self, *, states=None, live=None, mapping=None, configured=True):
        self.states = states or {}
        self.live = live or {}
        self.mapping = mapping or {}
        self.configured = configured
        self.lookups = []

    def is_configured(self):
        return self.configured

    def get_state(self, entity_id):
        self.lookups.append(entity_id)
        return deepcopy(self.states.get(entity_id))

    def get_live(self):
        return deepcopy(self.live)

    def get_mapping(self):
        return deepcopy(self.mapping)


class Geography:
    def __init__(self, *, addresses=None, places=None, stations=None):
        self.addresses = addresses or {}
        self.places = places or {}
        self.stations = stations or []
        self.lookups = []

    def geocode(self, address, city="", provider="", api_key=None):
        self.lookups.append(("geocode", address, city))
        return deepcopy(self.addresses.get((address, city)))

    def reverse_place(self, lat, lon, provider="", api_key=None):
        self.lookups.append(("reverse_place", lat, lon))
        return deepcopy(self.places.get((lat, lon)))

    def find_nearby(self, lat, lon, radius_m, limit=25, name_filter=""):
        self.lookups.append(("find_nearby", lat, lon, radius_m, limit, name_filter))
        return deepcopy(self.stations[:limit])
