import ipaddress
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from starlette.datastructures import Headers

from .audit import audit_auth_failure
from .config import Config, host_name
from .tokens import Principal, authenticate_digest, token_digest


_AUTHORIZATION = re.compile(r"Bearer ([A-Za-z0-9_-]{43})\Z", re.IGNORECASE | re.ASCII)
_AUTHORITY = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)(?::([0-9]{1,5}))?\Z", re.ASCII)
AuthHook = Callable[[Config, Headers, str | None], bool]


def _authority(value):
    match = _AUTHORITY.fullmatch(value)
    if match is None or (match[2] is not None and not 1 <= int(match[2]) <= 65535):
        raise ValueError
    name = host_name(match[1].removeprefix("[").removesuffix("]"))
    if match[1].startswith("[") and ":" not in name:
        raise ValueError
    return name


def origin_allowed(config: Config, headers: Headers) -> bool:
    hosts, origins = headers.getlist("host"), headers.getlist("origin")
    if len(hosts) != 1 or len(origins) > 1:
        return False
    try:
        if _authority(hosts[0]) not in config.allowed_hosts:
            return False
        if not origins:
            return True
        origin = origins[0]
        if not origin.isascii() or any(ord(char) < 33 or ord(char) > 126 for char in origin):
            return False
        if any(delimiter in origin for delimiter in ("?", "#")):
            return False
        url = urlsplit(origin)
        origin_host = _authority(url.netloc)
        if url.path or origin_host not in config.allowed_hosts:
            return False
        if url.scheme == "https":
            return True
        return url.scheme == "http" and (origin_host == "localhost" or ipaddress.ip_address(origin_host).is_loopback)
    except ValueError:
        return False


def _ip(value):
    if not isinstance(value, str) or "%" in value:
        return None
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def source_address(config: Config, headers: Headers, peer) -> str | None:
    direct = _ip(peer[0]) if peer else None
    if direct is None or direct not in config.trusted_proxies:
        return direct
    if config.route == "cloudflare":
        claimed = headers.getlist("cf-connecting-ip")
        if len(claimed) == 1 and (client := _ip(claimed[0])):
            return client
    forwarded = headers.getlist("x-forwarded-for")
    if len(forwarded) == 1:
        chain = [_ip(address.strip()) for address in forwarded[0].split(",")]
        if chain and all(chain):
            return chain[-1]
    return direct


@dataclass(frozen=True)
class Credential:
    principal: Principal
    digest: bytes = field(repr=False)


def route_permits(config: Config, principal: Principal) -> bool:
    if config.route == "tailscale":
        return True
    return (principal.elicitation_only and principal.expires_at is not None
            and principal.expires_at <= time.time() + 90 * 86400)


def request_credential(store, config: Config, headers: Headers, peer) -> Credential | None:
    values = headers.getlist("authorization")
    match = _AUTHORIZATION.fullmatch(values[0]) if len(values) == 1 else None
    if match is not None:
        digest = token_digest(match[1])
        principal = authenticate_digest(store, digest)
        if principal is not None and route_permits(config, principal):
            return Credential(principal, digest)
    audit_auth_failure(store, source_address(config, headers, peer))
    return None
