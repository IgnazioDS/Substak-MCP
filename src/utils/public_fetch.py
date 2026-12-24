# ABOUTME: HTTP fetching restricted to public internet addresses.
# ABOUTME: Stops user-supplied URLs from reaching localhost or private networks.

import ipaddress
import socket
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, AsyncIterator, List

import aiohttp
from aiohttp.abc import AbstractResolver
from yarl import URL

if TYPE_CHECKING:
    from aiohttp.abc import ResolveResult

MAX_REDIRECTS = 5
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
NAT64_NETWORK = ipaddress.IPv6Network("64:ff9b::/96")


class BlockedAddressError(ValueError):
    """Raised when a URL does not point to a public internet address"""


def is_public_address(address: str) -> bool:
    """Check whether an IP address is reachable on the public internet"""
    parsed = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(parsed, ipaddress.IPv6Address):
        # These formats carry an IPv4 address, which is the real destination
        embedded = parsed.ipv4_mapped or parsed.sixtofour
        if parsed in NAT64_NETWORK:
            embedded = ipaddress.IPv4Address(int(parsed) & 0xFFFFFFFF)
        if embedded is not None:
            return is_public_address(str(embedded))
    return parsed.is_global and not parsed.is_multicast


class PublicResolver(AbstractResolver):
    """DNS resolver that only returns public addresses.

    Checking the addresses that the connection will use, rather than resolving
    beforehand, leaves no gap for a DNS answer to change in between.
    """

    def __init__(self) -> None:
        self._resolver = aiohttp.ThreadedResolver()

    async def resolve(
        self,
        host: str,
        port: int = 0,
        family: socket.AddressFamily = socket.AF_INET,
    ) -> "List[ResolveResult]":
        """Resolve a host, keeping only its public addresses"""
        results = await self._resolver.resolve(host, port, family)
        public_results = [item for item in results if is_public_address(item["host"])]
        if not public_results:
            raise BlockedAddressError(f"{host} is not a public internet address")
        return public_results

    async def close(self) -> None:
        """Release the underlying resolver"""
        await self._resolver.close()


def public_session(**kwargs: Any) -> aiohttp.ClientSession:
    """Create a client session that can only connect to public hosts"""
    connector = aiohttp.TCPConnector(resolver=PublicResolver())
    return aiohttp.ClientSession(connector=connector, **kwargs)


@asynccontextmanager
async def open_public_url(
    session: aiohttp.ClientSession, url: str, *, allow_redirects: bool = True
) -> AsyncIterator[aiohttp.ClientResponse]:
    """Open a URL from a public_session, checking the target of every redirect

    Args:
        session: A session created by public_session
        url: The URL to fetch
        allow_redirects: Whether to follow redirects

    Raises:
        BlockedAddressError: If the URL or a redirect is not a public http(s) URL
    """
    current_url = url
    for _ in range(MAX_REDIRECTS + 1):
        _check_url(current_url)
        async with session.get(current_url, allow_redirects=False) as response:
            location = (
                response.headers.get("Location")
                if allow_redirects and response.status in REDIRECT_STATUSES
                else None
            )
            if not location:
                yield response
                return
        current_url = str(URL(current_url).join(URL(location)))
    raise ValueError(f"Too many redirects while fetching {url}")


def _check_url(url: str) -> None:
    """Reject non-http URLs and IP literals, which never reach the resolver"""
    parsed = URL(url)
    if parsed.scheme not in ("http", "https") or not parsed.host:
        raise BlockedAddressError("Only public http(s) URLs can be fetched")
    try:
        is_public = is_public_address(parsed.host)
    except ValueError:
        return  # A hostname, checked by PublicResolver when connecting
    if not is_public:
        raise BlockedAddressError(f"{parsed.host} is not a public internet address")
