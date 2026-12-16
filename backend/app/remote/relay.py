"""A regional poller's listener for its child nodes (multi-level, Task 10.1).

Children point POLLER_UPSTREAM_URL at this node instead of the centre.
Their batches are stored in the regional buffer *as received* -- body and
the child's own credential -- and forwarded upstream in order with this
node's name appended to X-Poller-Via and its own token as
X-Poller-Via-Token. The central server authenticates the child by the
child's credential and the relay by its token, and checks the relay is one
of the child's upstream nodes; this node never needs the children's secrets
beyond passing their header along.

Heartbeats and config requests are not buffered: they are forwarded live,
and answered 503 when the upstream is unreachable, which a child treats as
"link down" (it keeps polling on its cached config).
"""
from __future__ import annotations

import gzip
import io
import json
import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

log = logging.getLogger("remote_poller")
MAX_BODY = 64 * 1024 * 1024


def build_app(node) -> FastAPI:
    app = FastAPI(title="NMS regional poller relay", docs_url=None, redoc_url=None, openapi_url=None)

    def child_headers(request: Request) -> dict:
        auth = request.headers.get("authorization") or ""
        if not auth.lower().startswith("bearer nmsp_"):
            raise HTTPException(401, "A poller token is required")
        h = {"Authorization": auth}
        for k, name in (("content-type", "Content-Type"), ("content-encoding", "Content-Encoding"),
                        ("x-poller-via", "X-Poller-Via")):
            if request.headers.get(k):
                h[name] = request.headers[k]
        return h

    async def body_of(request: Request) -> bytes:
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_BODY:
                raise HTTPException(413, "Batch too large")
        return bytes(raw)

    @app.get("/healthz")
    async def healthz():
        return {"node": node.s.node, "upstream_ok": node.upstream_ok, **node.buffer.stats()}

    @app.post("/api/collect/batch")
    async def batch(request: Request):
        headers = child_headers(request)
        raw = await body_of(request)
        try:
            data = raw
            if (request.headers.get("content-encoding") or "").lower() == "gzip":
                data = gzip.GzipFile(fileobj=io.BytesIO(raw)).read(256 * 1024 * 1024)
            doc = json.loads(data)
            batch_id = str(doc["batch_id"])[:64]
            child = str(doc.get("node") or "")[:64]
            items = len(doc.get("items") or [])
        except Exception:
            raise HTTPException(400, "Not a batch")
        created = node.buffer.add(f"relay:{child}:{batch_id}", "relay", raw, headers, items=items)
        return {"status": "stored" if created else "duplicate", "batch_id": batch_id,
                "relayed_by": node.s.node}

    async def forward(request: Request, method: str, path: str) -> Response:
        headers = child_headers(request)
        via = [v for v in (headers.pop("X-Poller-Via", "") or "").split(",") if v]
        headers["X-Poller-Via"] = ",".join(via + [node.s.node])
        headers["X-Poller-Via-Token"] = node.s.token
        body = await body_of(request) if method == "POST" else None
        from app.remote.node import UpstreamError
        try:
            status, h, data = await node.upstream.request(method, path, body=body, headers=headers)
        except UpstreamError as e:
            raise HTTPException(503, f"Upstream unreachable from {node.s.node}: {e}")
        return Response(content=data, status_code=status,
                        media_type=h.get("Content-Type") or h.get("content-type") or "application/json")

    @app.post("/api/collect/heartbeat")
    async def heartbeat(request: Request):
        return await forward(request, "POST", "/api/collect/heartbeat")

    @app.get("/api/collect/config")
    async def config(request: Request):
        return await forward(request, "GET", "/api/collect/config?" + str(request.url.query))

    return app


async def serve(node) -> None:
    import uvicorn
    cfg = uvicorn.Config(build_app(node), host=node.s.relay_host, port=node.s.relay_port,
                         log_level="warning", ssl_certfile=node.s.relay_tls_cert,
                         ssl_keyfile=node.s.relay_tls_key)
    log.info(f"Relay for child pollers listening on {node.s.relay_host}:{node.s.relay_port}")
    await uvicorn.Server(cfg).serve()
