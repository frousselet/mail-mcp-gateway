"""A WebDAV server on a folder of the disk, as an httpx transport (for the
blocking client the share backend uses).

Enough of RFC 4918 for the gateway: PROPFIND (depth 0 and 1), GET with a
Range, PUT with If-None-Match, MKCOL, MOVE with Overwrite, DELETE. Basic
authentication with one username and password. It answers a folder named
without its "/" with a redirect, as Apache does.
"""

from __future__ import annotations

import base64
import shutil
from email.utils import formatdate
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

import httpx


class FakeWebDav:
    def __init__(self, root: Path, *, prefix: str = "/dav", username: str = "mmg",
                 password: str = "S3cret-pass"):
        self.root = Path(root)
        self.prefix = prefix.rstrip("/")
        self.username = username
        self.password = password
        self.requests: list[tuple[str, str]] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _local(self, path: str) -> Path | None:
        path = unquote(path)
        if not path.startswith(self.prefix + "/") and path != self.prefix:
            return None
        inside = [p for p in path[len(self.prefix):].split("/") if p]
        if ".." in inside:
            return None
        return self.root.joinpath(*inside)

    def _href(self, local: Path) -> str:
        inside = local.relative_to(self.root).parts
        href = self.prefix + "/" + "/".join(quote(p, safe="") for p in inside)
        return href + ("/" if local.is_dir() and inside else "")

    def _entry(self, local: Path) -> str:
        stat = local.stat()
        if local.is_dir():
            props = "<d:resourcetype><d:collection/></d:resourcetype>"
        else:
            props = f"<d:resourcetype/><d:getcontentlength>{stat.st_size}</d:getcontentlength>"
        props += f"<d:getlastmodified>{formatdate(stat.st_mtime, usegmt=True)}</d:getlastmodified>"
        return (
            f"<d:response><d:href>{escape(self._href(local))}</d:href><d:propstat><d:prop>"
            f"{props}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        expected = "Basic " + base64.b64encode(
            f"{self.username}:{self.password}".encode()).decode()
        if request.headers.get("Authorization") != expected:
            return httpx.Response(401, headers={"WWW-Authenticate": 'Basic realm="dav"'})
        local = self._local(request.url.path)
        if local is None:
            return httpx.Response(403)
        folder_form = request.url.path.endswith("/")
        method = request.method
        if method == "PROPFIND":
            if not local.exists():
                return httpx.Response(404)
            if local.is_dir() and not folder_form and local != self.root:
                return httpx.Response(301, headers={"Location": request.url.path + "/"})
            entries = [local]
            if local.is_dir() and request.headers.get("Depth") == "1":
                entries += sorted(local.iterdir())
            body = ('<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:">'
                    + "".join(self._entry(e) for e in entries) + "</d:multistatus>")
            return httpx.Response(207, content=body.encode())
        if method == "GET":
            if not local.is_file():
                return httpx.Response(404)
            data = local.read_bytes()
            wanted = request.headers.get("Range", "")
            if wanted.startswith("bytes=0-"):
                end = int(wanted.split("-", 1)[1])
                return httpx.Response(206, content=data[: end + 1])
            return httpx.Response(200, content=data)
        if method == "PUT":
            if not local.parent.is_dir():
                return httpx.Response(409)
            if local.exists() and request.headers.get("If-None-Match") == "*":
                return httpx.Response(412)
            if local.is_dir():
                return httpx.Response(405)
            existed = local.exists()
            local.write_bytes(request.content)
            return httpx.Response(204 if existed else 201)
        if method == "MKCOL":
            if local.exists():
                return httpx.Response(405)
            if not local.parent.is_dir():
                return httpx.Response(409)
            local.mkdir()
            return httpx.Response(201)
        if method == "MOVE":
            target = self._local(urlsplit(request.headers.get("Destination", "")).path)
            if target is None:
                return httpx.Response(403)
            if not local.exists():
                return httpx.Response(404)
            if not target.parent.is_dir():
                return httpx.Response(409)
            existed = target.exists()
            if existed and request.headers.get("Overwrite", "T") == "F":
                return httpx.Response(412)
            if existed:
                shutil.rmtree(target) if target.is_dir() else target.unlink()
            local.rename(target)
            return httpx.Response(204 if existed else 201)
        if method == "DELETE":
            if not local.exists():
                return httpx.Response(404)
            shutil.rmtree(local) if local.is_dir() else local.unlink()  # recursive, as RFC 4918
            return httpx.Response(204)
        return httpx.Response(405)
