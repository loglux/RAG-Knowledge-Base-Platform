"""The real address of a visitor behind reverse proxies.

Rate limits and audit records are per address. Behind a proxy every request
comes from the proxy, so one person guessing passwords would lock everybody
out. X-Forwarded-For is believed only when the request comes from a proxy
listed in TRUSTED_PROXIES - anyone else can write whatever they like into it.
"""

import ipaddress
import logging
import socket
import time
from typing import List, Optional, Tuple, Union

from starlette.requests import Request

from app.config import settings

logger = logging.getLogger(__name__)

Network = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]

# Host names are resolved again after this long: containers change addresses.
CACHE_SECONDS = 60.0
_cache: Tuple[float, str, List[Network]] = (0.0, "", [])


def _resolve(spec: str) -> List[Network]:
    """Addresses, networks and host names, comma separated."""
    networks: List[Network] = []
    for item in (part.strip() for part in spec.split(",")):
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
            continue
        except ValueError:
            pass
        try:
            found = socket.getaddrinfo(item, None)
        except OSError:
            logger.debug("Trusted proxy %r does not resolve", item)
            continue
        networks.extend(ipaddress.ip_network(str(entry[4][0])) for entry in found)
    return networks


def _trusted() -> List[Network]:
    global _cache
    spec = settings.TRUSTED_PROXIES
    expires, cached_spec, networks = _cache
    if cached_spec != spec or time.monotonic() >= expires:
        networks = _resolve(spec)
        _cache = (time.monotonic() + CACHE_SECONDS, spec, networks)
    return networks


def _is_trusted(address: str, networks: List[Network]) -> Optional[bool]:
    """None when the text is not an address at all."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return None
    return any(parsed in network for network in networks)


def client_address(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    networks = _trusted()
    if not _is_trusted(peer, networks):
        return peer
    # Each proxy appends the address it saw, so read from the right and stop at
    # the first one that is not ours: what stands left of it is hearsay.
    forwarded = request.headers.get("x-forwarded-for", "")
    address = peer
    for hop in reversed([part.strip() for part in forwarded.split(",") if part.strip()]):
        trusted = _is_trusted(hop, networks)
        if trusted is None:
            break
        address = hop
        if not trusted:
            break
    return address
