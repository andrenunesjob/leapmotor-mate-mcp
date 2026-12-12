import ipaddress
import logging
import os
import re
import threading
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from .catalog import OPERATIONS
from .results import Error, ToolError


log = logging.getLogger(__name__)
_DEFAULT_KEYS = {"enabled", "control_enabled", "probe", "route", "allowed_hosts", "trusted_proxies",
                 "limits", "cloudflare", "confirm"}
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z", re.ASCII)


def state_dir() -> Path:
    return Path(os.environ.get("MATE_MCP_DIR", "/data/mcp/"))


def host_name(value: str) -> str:
    """Canonical DNS hostname or IP literal; no port, wildcard, or trailing dot."""
    if not value.isascii() or not value or len(value) > 253 or "%" in value:
        raise ValueError
    lowered = value.lower()
    try:
        return str(ipaddress.ip_address(lowered))
    except ValueError:
        if not all(_HOST_LABEL.fullmatch(label) for label in lowered.split(".")):
            raise ValueError from None
        return lowered


@dataclass(frozen=True)
class Config:
    enabled: bool = False
    control_enabled: bool = False
    probe: bool = False
    route: str = "tailscale"
    allowed_hosts: frozenset[str] = frozenset()
    trusted_proxies: frozenset[str] = frozenset()
    requests_per_minute: int = 60
    team_domain: str = ""
    audience: str = ""
    rule_generation: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    confirm: Mapping[str, bool] = field(default_factory=lambda: MappingProxyType({}))


def _table(data, key, allowed):
    value = data.get(key, {})
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError(key)
    return value


def _values(data, key, normalize):
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(key)
    try:
        return frozenset(normalize(item) for item in value)
    except ValueError:
        raise ValueError(key) from None


def _ip(value):
    if "%" in value:
        raise ValueError
    return str(ipaddress.ip_address(value))


def _parse(data) -> Config:
    if set(data) - _DEFAULT_KEYS:
        raise ValueError("top-level keys")
    flags = {key: data.get(key, False) for key in ("enabled", "control_enabled", "probe")}
    for key, value in flags.items():
        if type(value) is not bool:
            raise ValueError(key)
    route = data.get("route", "tailscale")
    if route not in ("tailscale", "cloudflare"):
        raise ValueError("route")
    hosts = _values(data, "allowed_hosts", host_name)
    if flags["enabled"] and not hosts:
        raise ValueError("allowed_hosts")
    proxies = _values(data, "trusted_proxies", _ip)
    limits = _table(data, "limits", {"requests_per_minute"})
    rpm = limits.get("requests_per_minute", 60)
    if type(rpm) is not int or rpm < 1:
        raise ValueError("limits.requests_per_minute")
    cf = _table(data, "cloudflare", {"team_domain", "audience"})
    domain, audience = cf.get("team_domain", ""), cf.get("audience", "")
    if not isinstance(domain, str) or (domain and not domain.lower().endswith(".cloudflareaccess.com")):
        raise ValueError("cloudflare.team_domain")
    if domain:
        try:
            domain = host_name(domain)
        except ValueError:
            raise ValueError("cloudflare.team_domain") from None
    if not isinstance(audience, str) or any(c.isspace() for c in audience):
        raise ValueError("cloudflare.audience")
    if flags["enabled"] and route == "cloudflare" and not (domain and audience):
        raise ValueError("cloudflare")
    confirm = _table(data, "confirm", OPERATIONS.keys())
    if not all(type(value) is bool for value in confirm.values()):
        raise ValueError("confirm")
    return Config(**flags, route=route, allowed_hosts=hosts, trusted_proxies=proxies,
                  requests_per_minute=rpm, team_domain=domain, audience=audience,
                  confirm=MappingProxyType(confirm))


class RuleGenerations:
    """Owned by ConfigLoader. Observe under its publication lock; None means invalid/unavailable."""

    def __init__(self):
        self._rules = {}
        self._versions = {name: 0 for name in OPERATIONS}

    def observe(self, config):
        rules = {} if config is None else {
            name: config.confirm.get(name, op.confirmation) for name, op in OPERATIONS.items()
        }
        for name in self._versions:
            if rules.get(name) != self._rules.get(name):
                self._versions[name] += 1
        self._rules = rules
        return MappingProxyType(self._versions.copy())


class ConfigLoader:
    def __init__(self, directory: Path):
        self.path = directory / "config.toml"
        self._lock = threading.RLock()
        self._rules = RuleGenerations()
        self._stamp = None
        self._config = Config()

    def read(self) -> Config:
        with self._lock:
            try:
                stat = self.path.stat()
                stamp = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
                if stamp != self._stamp:
                    with self.path.open("rb") as source:
                        self._config = _parse(tomllib.load(source))
                    self._stamp = stamp
            except FileNotFoundError:
                self._stamp, self._config = None, Config()
            except (OSError, UnicodeError, tomllib.TOMLDecodeError):
                log.warning("Invalid MCP config: config.toml")
                self._stamp, self._config = None, Config()
            except ValueError as exc:
                log.warning("Invalid MCP config: %s", exc)
                self._stamp, self._config = stamp, Config()
            if not self._config.rule_generation:
                active = self._config.enabled and not self._config.probe
                versions = self._rules.observe(self._config if active else None)
                self._config = replace(self._config, rule_generation=versions)
            return self._config

    @contextmanager
    def guard(self, config, operation):
        """Hold publication only until the executor takes ownership of the effect."""
        with self._lock:
            current = self.read()
            if (not current.enabled or current.probe or current.route != config.route
                    or current.allowed_hosts != config.allowed_hosts
                    or current.control_enabled != config.control_enabled
                    or current.rule_generation[operation] != config.rule_generation[operation]):
                raise ToolError(Error.CONFLICT)
            yield


def require_scope(config: Config, scopes: frozenset[str], scope: str) -> None:
    if scope not in scopes or (scope in {"control", "admin"} and not config.control_enabled):
        raise ToolError(Error.FORBIDDEN)
