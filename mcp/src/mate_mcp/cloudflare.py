"""Cloudflare Access verification for the opt-in tunnel route."""
import asyncio
import time
from dataclasses import dataclass

import httpx
import jwt

from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

from .config import Config


def assertion(headers):
    values = headers.getlist("cf-access-jwt-assertion")
    if len(values) != 1 or len(values[0]) > 16384:
        return None
    try:
        header = jwt.get_unverified_header(values[0])
    except (jwt.PyJWTError, ValueError, RecursionError):
        return None
    kid = header.get("kid")
    if header.get("alg") == "RS256" and isinstance(kid, str) and kid:
        return values[0], kid
    return None


async def fetch_keys(domain):
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        response = await client.get(f"https://{domain}/cdn-cgi/access/certs")
        response.raise_for_status()
        return {key.key_id: key.key for key in jwt.PyJWKSet.from_dict(response.json()).keys
                if key.key_type == "RSA" and key.algorithm_name == "RS256"
                and key.public_key_use in (None, "sig") and key.key_id}


@dataclass(frozen=True)
class KeySet:
    domain: str
    keys: dict[str, RSAPublicKey]
    expires: float


class Access:
    """Refresh keys only at HTTP entry. Synchronous policy checks never perform I/O."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.snapshot = KeySet("", {}, 0)
        self.refresh_after = 0

    async def prepare(self, config: Config, headers):
        token = assertion(headers)
        if not token:
            return
        async with self.lock:
            now = time.monotonic()
            current = self.snapshot
            if config.team_domain != current.domain:
                self.snapshot = KeySet(config.team_domain, {}, 0)
            elif now < self.refresh_after or (now < current.expires and token[1] in current.keys):
                return
            self.refresh_after = now + 30
            try:
                async with asyncio.timeout(5):
                    keys = await fetch_keys(config.team_domain)
            except (httpx.HTTPError, TimeoutError, jwt.PyJWTError, ValueError, TypeError,
                    KeyError, AttributeError, OverflowError, RecursionError):
                return
            self.snapshot = KeySet(config.team_domain, keys, now + 300)

    def __call__(self, config, headers, source):
        if config.route == "tailscale":
            return True
        token = assertion(headers)
        current = self.snapshot
        if not token or current.domain != config.team_domain or time.monotonic() >= current.expires:
            return False
        encoded, kid = token
        if kid not in current.keys:
            return False
        try:
            claims = jwt.decode(encoded, current.keys[kid], algorithms=["RS256"],
                                issuer=f"https://{config.team_domain}", audience=config.audience,
                                options={"require": ["iss", "aud", "exp"]})
            return type(claims["exp"]) is int
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError):
            return False
