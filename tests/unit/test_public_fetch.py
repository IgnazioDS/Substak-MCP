# ABOUTME: Verifies URL tools only reach public internet addresses.
# ABOUTME: Uses a real local HTTP server to prove private targets are never contacted.

import socket
from unittest.mock import Mock

import aiohttp
import pytest
from aiohttp import web

from src.handlers.developer_surface_handler import DeveloperSurfaceHandler
from src.handlers.image_handler import ImageHandler
from src.handlers.research_handler import ResearchHandler
from src.utils import public_fetch
from src.utils.public_fetch import BlockedAddressError, is_public_address


@pytest.fixture
async def local_server():
    """Serve every path locally; /redirect points at a private address."""
    hits = []

    async def handle(request):
        hits.append(request.path)
        if request.path == "/redirect":
            raise web.HTTPFound("http://10.0.0.1/private")
        if request.path == "/hop":
            raise web.HTTPFound("/final")
        return web.Response(text="internal")

    app = web.Application()
    app.router.add_get("/{tail:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    yield port, hits
    await runner.cleanup()


@pytest.mark.parametrize(
    "address, public",
    [
        ("8.8.8.8", True),
        ("2606:4700:4700::1111", True),
        ("127.0.0.1", False),
        ("10.0.0.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("0.0.0.0", False),
        ("224.0.0.1", False),
        ("::1", False),
        ("::ffff:127.0.0.1", False),
        ("64:ff9b::7f00:1", False),
        ("fe80::1%en0", False),
        ("fd00::1", False),
    ],
)
def test_is_public_address(address, public):
    assert is_public_address(address) is public


@pytest.mark.parametrize("host", ["127.1", "2130706433"])
async def test_shorthand_ip_addresses_are_never_contacted(local_server, host):
    port, hits = local_server

    # aiohttp rejects these itself; older versions leave it to the resolver
    with pytest.raises((BlockedAddressError, aiohttp.InvalidURL)):
        await DeveloperSurfaceHandler().get_publication_rss_feed(
            f"http://{host}:{port}"
        )

    assert hits == []


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::ffff:127.0.0.1]"])
async def test_url_tools_never_contact_private_hosts(local_server, host):
    port, hits = local_server
    url = f"http://{host}:{port}"

    with pytest.raises(BlockedAddressError):
        await DeveloperSurfaceHandler().get_publication_rss_feed(url)
    with pytest.raises(BlockedAddressError):
        await ResearchHandler().inspect_url(f"{url}/p/post")
    client = Mock()
    with pytest.raises(BlockedAddressError):
        await ImageHandler(client).upload_image(f"{url}/image.png")

    client.get_image.assert_not_called()
    assert hits == []


async def test_redirects_are_checked_at_every_hop(local_server, monkeypatch):
    port, hits = local_server
    monkeypatch.setattr(
        public_fetch,
        "is_public_address",
        lambda address: address == "127.0.0.1" or is_public_address(address),
    )

    async with public_fetch.public_session() as session:
        async with public_fetch.open_public_url(
            session, f"http://127.0.0.1:{port}/hop"
        ) as response:
            assert response.status == 200
        with pytest.raises(BlockedAddressError):
            async with public_fetch.open_public_url(
                session, f"http://127.0.0.1:{port}/redirect"
            ):
                pass

    assert hits == ["/hop", "/final", "/redirect"]


async def test_hostnames_resolving_to_private_addresses_are_blocked(monkeypatch):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        return [
            {
                "hostname": host,
                "host": "192.168.1.1",
                "port": port,
                "family": socket.AF_INET,
                "proto": 0,
                "flags": 0,
            }
        ]

    monkeypatch.setattr(aiohttp.ThreadedResolver, "resolve", resolve)

    with pytest.raises(BlockedAddressError):
        await DeveloperSurfaceHandler().get_publication_rss_feed("https://evil.example")


async def test_non_http_schemes_are_rejected():
    async with public_fetch.public_session() as session:
        with pytest.raises(BlockedAddressError):
            async with public_fetch.open_public_url(session, "file:///etc/passwd"):
                pass
