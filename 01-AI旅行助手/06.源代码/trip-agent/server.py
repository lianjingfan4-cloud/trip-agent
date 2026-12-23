"""Same-origin HTTP adapter for Trip Agent. Run locally with Python 3.10+."""

import json
import os
import re
import threading
import time
from collections import deque
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import facts
import quota as quota_mod
from trip import domain, fares

try:
    from trip.agents import Supervisor
except ModuleNotFoundError as exc:
    if exc.name == "langgraph":
        raise SystemExit(
            "当前 Python 环境缺少 LangGraph。请按 README 安装 requirements.txt 后运行启动脚本。"
        ) from None
    raise
from trip.demo import Demo, example_request, sample
from trip.gateway import (
    ENDPOINT,
    MODEL,
    PROVIDER,
    REPO,
    ROOT,
    Gateway,
    GatewayError,
    compact,
    secret,
    valid_amap_key,
)
from trip.memory import Conflict, MemoryManager, Unavailable
from trip.tools import CityTools, route, weather
from trip.weather import guidance

PLANNING = {
    "/api/trips/example",
    "/api/trips/generate",
    "/api/trips/revise",
    "/api/demo/generate",
    "/api/demo/revise",
}
MEMORY = {"/api/memory/" + op for op in ("profile", "update", "learn", "confirm", "clear", "undo")}
MAX_BODY = 200_000
LIMITS = {"generate": 8, "revise": 12, "map": 30, "weather": 30, "demo": 30}
METERED = {"/api/trips/generate": "generate", "/api/trips/revise": "revise"}
ALLOWED_ORIGINS = {
    item.strip().rstrip("/")
    for item in os.getenv(
        "TRIP_AGENT_ALLOWED_ORIGINS",
        "https://lianjingfan4-cloud.github.io,"
        "http://127.0.0.1:8765,http://localhost:8765,"
        "http://127.0.0.1:8766,http://localhost:8766",
    ).split(",")
    if item.strip()
}
MODEL_SLOTS = threading.BoundedSemaphore(2)
AUX_SLOTS = threading.BoundedSemaphore(4)
LOCK = threading.Lock()
RECENT = {}
_QUOTA = None


def quota_manager():
    """Lazily open the SQLite quota store (outside the repository)."""
    global _QUOTA
    if _QUOTA is None:
        _QUOTA = quota_mod.QuotaManager()
    return _QUOTA


def reserve(path, client):
    """Separate the planner from cheap UI calls and expire unused client buckets."""
    category = {
        "/api/trips/generate": "generate",
        "/api/trips/revise": "revise",
        "/api/map/day": "map",
        "/api/weather/forecast": "weather",
    }.get(path, "demo")
    slot = MODEL_SLOTS if category in ("generate", "revise") else AUX_SLOTS
    with LOCK:
        now = time.monotonic()
        for key, history in list(RECENT.items()):
            while history and history[0] <= now - 60:
                history.popleft()
            if not history:
                del RECENT[key]
        bucket = (client, category)
        if len(RECENT.get(bucket, ())) >= LIMITS[category] or (
            bucket not in RECENT and len(RECENT) >= 512
        ):
            return None, 429
        if not slot.acquire(blocking=False):
            return None, 503
        RECENT.setdefault(bucket, deque()).append(now)
    return slot, 200


def gateway():
    return Gateway(secret())


def memory_for(token):
    default = Path.home() / ".trip-agent" / "memory.sqlite3"
    path = Path(os.getenv("TRIP_AGENT_MEMORY_DB") or default).expanduser().resolve()
    if path.is_relative_to(REPO) or path.suffix.lower() not in (".sqlite", ".sqlite3", ".db"):
        raise Unavailable("请把 TRIP_AGENT_MEMORY_DB 指向仓库外的 SQLite 数据库文件")
    return MemoryManager(path, token)


def trip_evidence(data):
    """Refresh server-owned evidence only. Never copy a client URL or rewrite the saved itinerary."""
    trip = data.get("trip")
    if not isinstance(trip, dict):
        raise ValueError("缺少行程")
    destination = domain.text(trip.get("destination"), 40, "目的地")
    party = domain.number(trip.get("party_size"), 1, 12, "人数")
    raw = domain.rows(trip.get("days"), 1, 10, "日期")
    days = domain.normalize(raw, len(raw))
    provider = CityTools(destination, lambda *_: None, enabled=trip.get("source") != "demo")
    ctx = facts.context(destination, provider=provider)
    ctx["tickets"] = facts.warm_tickets(ctx)
    return {
        "evidence": facts.evidence(days, ctx, party, domain.total(days)),
        "amap_usage": dict(provider.counts),
    }


def example_trip(data, emit=None):
    request = example_request(data)
    policy = request.get("sparse_policy", "strict")
    demo = Demo(example_policy=policy)
    result = Supervisor(demo, emit, ticket_lookup=facts.ticket_fact).run(request)
    return dict(
        domain.read_trip(request),
        **result,
        source="demo",
        complete_plan=True,
        data_note="示例未调用模型。公布票价见来源面板，食宿交通及其余费用为估算。零元预算不代表已确认免费。",
    )


def run(path, data, emit=None, token=None):
    if path in MEMORY:
        return memory_for(token).manage(path.rsplit("/", 1)[1], data)
    if path == "/api/weather/forecast":
        forecast = weather(data)
        return dict(forecast, guidance=guidance(data, forecast))
    if path == "/api/map/day":
        return route(data)
    if path == "/api/trips/evidence":
        return trip_evidence(data)
    if path == "/api/trips/example":
        return example_trip(data, emit)
    demo = path.startswith("/api/demo/")
    revise = path.endswith("/revise")
    if demo and not revise:
        data = sample()
    memory = memory_for(token) if not demo and token is not None else None
    supervisor = Supervisor(
        Demo() if demo else gateway(), emit, memory=memory, ticket_lookup=facts.ticket_fact
    )
    result = supervisor.run(data, revise)
    result["source"] = "demo" if demo else PROVIDER
    if demo and not revise:
        result["trip"] = data
    return result


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / "web"), **kwargs)

    def log_message(self, *args):
        pass

    def list_directory(self, path):
        self.send_error(404)
        return None

    def _origin_allowed(self, origin):
        if not origin:
            return False
        origin = origin.rstrip("/")
        parsed = urlsplit(origin)
        if parsed.scheme in ("http", "https") and parsed.hostname in ("127.0.0.1", "localhost"):
            return True
        if origin in ALLOWED_ORIGINS:
            return True
        host = self.headers.get("Host", "")
        return bool(host) and origin in ("http://" + host, "https://" + host)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        origin = self.headers.get("Origin")
        if origin and self._origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin.rstrip("/"))
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, Accept, X-Trip-Client, X-Trip-Profile, X-Pinggy-No-Screen",
            )
            self.send_header("Access-Control-Max-Age", "600")
        super().end_headers()

    def _identity(self):
        """Return (device, network-fingerprint) without retaining raw IP addresses."""
        raw = (self.headers.get("X-Trip-Client") or "").strip()
        device = raw if re.fullmatch(r"[A-Za-z0-9_-]{8,64}", raw) else None
        peer = self.client_address[0]
        if peer in ("127.0.0.1", "::1"):
            # cloudflared connects from loopback and Cloudflare overwrites CF-Connecting-IP.
            forwarded = (self.headers.get("CF-Connecting-IP") or "").strip()
            if not forwarded:
                forwarded = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            ip = forwarded or peer
        else:
            ip = peer
        user_agent = self.headers.get("User-Agent", "")
        return device, quota_manager().net_id(ip, user_agent)

    def do_OPTIONS(self):
        if not self.path.startswith("/api/"):
            return self.send_error(404)
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def reply(self, code, result):
        body = compact(result).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/api/quota":
            device, net = self._identity()
            state = quota_manager().snapshot(device, net)
            state["message"] = quota_mod.block_message(state) if state.get("blocked") else ""
            return self.reply(200, state)
        if self.path == "/api/health":
            amap = secret("amap")
            self.reply(
                200,
                dict(
                    ready=bool(secret()),
                    provider=ENDPOINT.name,
                    model=MODEL,
                    railway=fares.configured() or ("amap" if valid_amap_key(amap) else ""),
                    flight=bool(secret("flight")),
                    amap=valid_amap_key(amap),
                    amap_status="configured"
                    if valid_amap_key(amap)
                    else "invalid_format"
                    if amap
                    else "missing",
                    architecture="supervisor",
                    workflow="langgraph",
                    weather="Open-Meteo",
                ),
            )
        elif self.path.startswith("/api/"):
            self.reply(404, {"error": "接口不存在"})
        else:
            super().do_GET()

    def packet(self, kind, value):
        self.wfile.write((compact({"type": kind, "data": value}) + "\n").encode())
        self.wfile.flush()

    def do_POST(self):
        path = self.path.split("?")[0]
        if path not in PLANNING | MEMORY | {
            "/api/map/day",
            "/api/weather/forecast",
            "/api/trips/evidence",
        }:
            return self.reply(404, {"error": "接口不存在"})
        self.path = path
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        same_origin = not origin or origin.rstrip("/") in ("http://" + host, "https://" + host)
        if origin and not same_origin and not self._origin_allowed(origin):
            return self.reply(403, {"error": "请求来源不被允许"})
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error": "请发送 JSON"})
        size = self.headers.get("Content-Length", "")
        if not size.isdigit() or len(size) > 7 or not 0 < int(size) <= MAX_BODY:
            return self.reply(413, {"error": "请求过大或为空"})
        try:
            data = json.loads(self.rfile.read(int(size)))
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, RecursionError):
            return self.reply(400, {"error": "无法读取请求内容"})
        quota_id = None
        if path in METERED:
            device, net = self._identity()
            reservation = quota_manager().reserve(device, net, METERED[path])
            if not reservation["ok"]:
                state = reservation["quota"]
                return self.reply(
                    429,
                    {
                        "error": quota_mod.block_message(state),
                        "code": "quota_exceeded",
                        "quota": state,
                    },
                )
            quota_id = reservation["id"]
        slot = None
        if path not in MEMORY:
            client = self.headers.get("X-Trip-Client", "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", client):
                client = self.client_address[0]
            slot, code = reserve(path, client)
            if slot is None:
                if quota_id is not None:
                    quota_manager().refund(quota_id)
                message = (
                    "请求过于频繁，请稍后再试" if code == 429 else "正在处理其他行程，请稍后重试"
                )
                return self.reply(code, {"error": message})
        ok = False
        try:
            ok = self.process(data, quota_id=quota_id)
        except (BrokenPipeError, ConnectionError):
            ok = False
        finally:
            if quota_id is not None:
                if ok:
                    quota_manager().commit(quota_id)
                else:
                    quota_manager().refund(quota_id)
            if slot:
                slot.release()

    def process(self, data, quota_id=None):
        stream = self.path in PLANNING and "application/x-ndjson" in self.headers.get("Accept", "")
        started = False

        def send(kind, value):
            nonlocal started
            if started:
                return self.packet(kind, value)
            started = True
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Connection", "close")
            self.end_headers()
            self.packet(kind, value)

        try:
            result = run(
                self.path,
                data,
                (lambda entry: send("progress", entry)) if stream else None,
                self.headers.get("X-Trip-Profile"),
            )
        except facts.CoverageError as exc:
            # The preflight runs before the first streamed progress event, so HTTP 409 is preserved.
            if started:
                send("error", exc.details)
            else:
                self.reply(409, exc.details)
            return False
        except Conflict as exc:
            code, message = 409, str(exc)
        except Unavailable as exc:
            code, message = 503, str(exc)
        except ValueError as exc:
            code, message = 400, str(exc)
        except GatewayError as exc:
            code, message = 502, str(exc)
        except ConnectionError:
            raise
        except Exception as exc:
            print("Trip Agent:", type(exc).__name__, flush=True)
            code, message = 500, "行程处理失败，请稍后再试"
        else:
            if quota_id is not None:
                device, net = self._identity()
                result["quota"] = quota_manager().snapshot(device, net)
            if stream:
                send("result", result)
            else:
                self.reply(200, result)
            return True
        if started or stream:
            send("error", message)
        else:
            self.reply(code, {"error": message})
        return False


if __name__ == "__main__":
    port = int(os.getenv("TRIP_AGENT_PORT", "8765"))
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as app:
        print(f"Trip Agent http://127.0.0.1:{port}/  {ENDPOINT.name} / {MODEL}", flush=True)
        try:
            app.serve_forever()
        except KeyboardInterrupt:
            pass
