"""The favicon: linked from every page, served at the paths browsers ask for."""

from __future__ import annotations

import httpx
import pytest
from asgi_lifespan import LifespanManager

from mail_mcp import assets, ui, web


@pytest.fixture
async def client():
    async with LifespanManager(web.build_app()) as manager, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=manager.app),
        base_url="https://gateway.test",
        follow_redirects=False,
    ) as http:
        yield http


def test_every_page_links_the_favicon():
    html = ui.page("<p>x</p>", title="Sign in")
    for name, version in assets.FAVICON_VERSIONS.items():
        assert f"/{name}?v={version}" in html
    assert 'rel="apple-touch-icon"' in html


def test_the_masthead_carries_the_postmark():
    html = ui.page("<p>x</p>", title="Sign in")
    assert '<svg class="mark" viewBox="0 0 48 28"' in html


async def test_the_favicons_are_served_without_signing_in(client):
    for name, (data, media_type) in assets.FAVICONS.items():
        version = assets.FAVICON_VERSIONS[name]
        bare = await client.get(f"/{name}")
        assert bare.status_code == 200
        assert bare.content == data
        assert bare.headers["content-type"].startswith(media_type)
        # Asked for by name alone, it may change: a day in the cache.
        assert bare.headers["cache-control"] == "public, max-age=86400"
        pinned = await client.get(f"/{name}?v={version}")
        assert "immutable" in pinned.headers["cache-control"]
        again = await client.get(f"/{name}", headers={"If-None-Match": f'"{version}"'})
        assert again.status_code == 304


def test_the_icon_files_are_what_they_say():
    svg, _ = assets.FAVICONS["favicon.svg"]
    assert svg.startswith(b"<svg")
    ico, _ = assets.FAVICONS["favicon.ico"]
    assert ico[:4] == b"\x00\x00\x01\x00"
    png, _ = assets.FAVICONS["apple-touch-icon.png"]
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
