"""Local project panel and read-only stdio MCP Apps adapter."""
import argparse
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
from pathlib import Path
import secrets
import sys
from threading import Lock
from urllib.parse import urlsplit

from install import DEFAULT_ROUTES, LEGACY_ROUTES, install
from models import PROFILES, ROLES, discover, validate_routes
from state import HERE, VERSION, git, snapshot

URI = "ui://plexus/project.html"
MIME = "text/html;profile=mcp-app"
SETTINGS_LIMIT = 16 * 1024
BRIDGE = """<script>
window.PLEXUS_MCP = true;
const send = data => parent.postMessage({jsonrpc:'2.0',...data}, '*');
addEventListener('message', e => {
  const m = e.data;
  if (e.source !== parent || m?.jsonrpc !== '2.0') return;
  if (m.id === 1 && m.result) send({method:'ui/notifications/initialized',params:{}});
  if (m.method === 'ui/notifications/tool-result') {
    const data = m.params?._meta?.plexus;
    if (data) window.renderPlexus(data);
  }
  if (m.method === 'ui/resource-teardown') send({id:m.id,result:{}});
});
addEventListener('DOMContentLoaded', () => send({id:1,method:'ui/initialize',params:{
  protocolVersion:'2026-01-26',appInfo:{name:'plexus',version:'__VERSION__'},appCapabilities:{}
}}));
</script>"""


def html(mcp=False):
    page = (HERE / "panel.html").read_text(encoding="utf-8")
    return page.replace("<script>", BRIDGE.replace("__VERSION__",VERSION)+"<script>", 1) if mcp else page


def dispatch(method, params, read):
    if method == "initialize":
        version = params.get("protocolVersion")
        return {"protocolVersion": version if version in ("2024-11-05","2025-03-26","2025-06-18","2025-11-25") else "2025-11-25",
                "serverInfo":{"name":"plexus","version":VERSION}, "capabilities":{"tools":{}, "resources":{}}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools":[{"name":"plexus_panel", "description":"Показать этапы, модели и расход проекта Плексуса",
            "inputSchema":{"type":"object","properties":{"thread":{"type":"string","description":"ID сессии Codex текущего проекта"}},"additionalProperties":False},
            "annotations":{"readOnlyHint":True,"openWorldHint":False},
            "_meta":{"ui":{"resourceUri":URI}}}]}
    if method == "resources/list":
        return {"resources":[{"name":"Плексус","uri":URI,"mimeType":MIME}]}
    if method == "resources/templates/list":
        return {"resourceTemplates":[]}
    if method == "resources/read" and params.get("uri") == URI:
        return {"contents":[{"uri":URI,"mimeType":MIME,"text":html(True)}]}
    if method == "tools/call" and params.get("name") == "plexus_panel":
        args = params.get("arguments", {})
        if not isinstance(args,dict) or set(args)-{"thread"}:
            raise LookupError
        if "thread" in args:
            if not isinstance(args["thread"],str) or not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}",args["thread"]):
                raise LookupError
            data = read(args["thread"])
        else:
            data = read()
        text = f"Плексус {VERSION} · эпиков {len(data['epics'])} · ролей {len(data['agents'])}"
        return {"content":[{"type":"text","text":text}], "_meta":{"plexus":data}}
    raise LookupError


def serve_mcp(read):
    for line in sys.stdin.buffer:
        rid = None
        try:
            msg = json.loads(line)
            if not isinstance(msg,dict) or not isinstance(msg.get("method"),str):
                raise ValueError
            if "id" not in msg:
                continue
            rid = msg["id"]
            result = dispatch(msg["method"],msg.get("params") or {},read)
            response = {"result":result}
        except LookupError:
            response = {"error":{"code":-32601,"message":"Unknown tool, method or resource"}}
        except (ValueError,TypeError,OSError,AttributeError):
            response = {"error":{"code":-32603,"message":"Проверьте параметры и файлы проекта"}}
        print(json.dumps({"jsonrpc":"2.0","id":rid,**response}), flush=True)


def settings_file(project):
    path = project / ".codex/plexus.json"
    if path.resolve() != path or path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Настройки проекта не должны быть ссылками")
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, sha256(b"").hexdigest()
    settings = json.loads(raw)
    if not isinstance(settings, dict):
        raise ValueError("Ожидался JSON-объект в .codex/plexus.json")
    return settings, sha256(raw).hexdigest()


def model_catalog():
    try:
        return discover()
    except (OSError, ValueError):
        return {}


def settings_view(project, token, catalog, settings, revision):
    profiles = {
        profile: {role: {"model": model, "effort": effort}
                  for role, (model, effort) in zip(ROLES, choices)}
        for profile, choices in PROFILES.items()
    }
    defaults = {"profile": "balanced", "roles": profiles["balanced"], "routes": DEFAULT_ROUTES}
    routes = LEGACY_ROUTES if settings is not None else DEFAULT_ROUTES
    settings = settings or {}
    profile = settings.get("profile", defaults["profile"])
    roles = settings.get("roles", profiles.get(profile, defaults["roles"]))
    routes = settings.get("routes", routes)
    settings_choices({"profile": profile, "roles": roles, "routes": routes, "revision": revision})
    try:
        branch = git(project, "branch", "--show-current")
        name = git(project, "config", "--get", "user.name")
        email = git(project, "config", "--get", "user.email")
    except FileNotFoundError:
        branch = name = email = ""
    return dict(project=project.name, version=VERSION, branch=branch, name=name, email=email,
                profile=profile, roles=roles, routes=routes, catalog=catalog, profiles=profiles,
                defaults=defaults, token=token, revision=revision)


def settings_choices(body):
    if not isinstance(body, dict) or not isinstance(body.get("revision"), str):
        raise ValueError("Укажите ревизию настроек")
    if set(body) == {"reset", "revision"} and body["reset"] is True:
        return "balanced", None, DEFAULT_ROUTES
    if set(body) != {"profile", "roles", "routes", "revision"}:
        raise ValueError("Укажите profile, roles и routes либо reset")
    profile, roles, routes = (body[key] for key in ("profile", "roles", "routes"))
    if profile not in (*PROFILES, "custom"):
        raise ValueError("Неизвестный профиль")
    if not isinstance(roles, dict) or set(roles) != set(ROLES):
        raise ValueError("Укажите настройки всех ролей")
    for role, choice in roles.items():
        if (not isinstance(choice, dict) or set(choice) != {"model", "effort"}
                or not all(isinstance(value, str) and value for value in choice.values())):
            raise ValueError(f"{role}: укажите модель и уровень размышления")
    return profile, roles, validate_routes(routes, DEFAULT_ROUTES, roles)


def server(read, port=0, *, project=None):
    project = project.resolve(strict=True) if project is not None else None
    token = secrets.token_urlsafe(32)
    write_lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        @property
        def local_host(self):
            return f"127.0.0.1:{self.server.server_port}"

        def local_request(self):
            return (self.headers.get_all("Host") == [self.local_host]
                    and self.headers.get("Sec-Fetch-Site") != "cross-site")

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/api/settings" and project is not None:
                origins = self.headers.get_all("Origin")
                if not self.local_request() or origins not in (None, [f"http://{self.local_host}"]):
                    return self.settings_error(403, "Требуется локальная панель проекта")
                try:
                    catalog = model_catalog()
                    with write_lock:
                        view = settings_view(project, token, catalog, *settings_file(project))
                except (ValueError, OSError, TypeError):
                    return self.settings_error(500, "Настройки проекта недоступны")
                return self.json_response(200, view)
            if not self.local_request():
                return self.send_error(403)
            if path == "/":
                mime, body = "text/html", html()
            elif path == "/api/state":
                try:
                    mime, body = "application/json", json.dumps(read(), ensure_ascii=False)
                except (ValueError, OSError, TypeError, KeyError):
                    return self.send_error(500,"Project state unavailable")
            else:
                return self.send_error(404)
            self.respond(200, mime, body)

        def do_POST(self):
            if urlsplit(self.path).path != "/api/settings" or project is None:
                return self.send_error(404)
            tokens = self.headers.get_all("X-Plexus-Token", [])
            if (not self.local_request()
                    or self.headers.get_all("Origin") != [f"http://{self.local_host}"]
                    or len(tokens) != 1
                    or not secrets.compare_digest(tokens[0].encode("utf-8"), token.encode("ascii"))):
                return self.settings_error(403, "Требуется локальная панель проекта и токен настроек")
            if (len(self.headers.get_all("Content-Type", [])) != 1
                    or self.headers.get_content_type() != "application/json"):
                return self.settings_error(415, "Ожидается application/json")
            lengths = self.headers.get_all("Content-Length", [])
            if ("Transfer-Encoding" in self.headers or len(lengths) != 1
                    or not re.fullmatch(r"[0-9]+", lengths[0])):
                return self.settings_error(400, "Укажите размер JSON в Content-Length")
            size = lengths[0].lstrip("0") or "0"
            if len(size) > len(str(SETTINGS_LIMIT)) or int(size) > SETTINGS_LIMIT:
                return self.settings_error(413, "Слишком большой JSON")
            try:
                self.connection.settimeout(5)
                raw = self.rfile.read(int(size))
                if len(raw) != int(size):
                    raise ValueError("Неполный JSON")
                body = json.loads(raw.decode("utf-8"))
                profile, roles, routes = settings_choices(body)
            except (TimeoutError, RecursionError, ValueError):
                return self.settings_error(400, "Проверьте JSON с настройками проекта")
            catalog = model_catalog()
            try:
                with write_lock:
                    _, revision = settings_file(project)
                    if body["revision"] != revision:
                        return self.settings_error(409, "Настройки изменились. Откройте настройки снова")
                    if not catalog:
                        return self.settings_error(503, "Каталог моделей Codex недоступен")
                    install(project, profile=profile, overrides=roles, routes=routes, catalog=catalog)
                    view = settings_view(project, token, catalog, *settings_file(project))
            except ValueError as error:
                return self.settings_error(400, str(error))
            except OSError:
                return self.settings_error(500, "Не удалось применить настройки проекта")
            return self.json_response(200, view)

        def settings_error(self, status, message):
            self.json_response(status, {"error": message})

        def json_response(self, status, body):
            self.respond(status, "application/json", json.dumps(body, ensure_ascii=False))

        def respond(self, status, mime, body):
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type",mime+"; charset=utf-8")
            self.send_header("Content-Length",str(len(data)))
            self.send_header("Cache-Control","no-store")
            self.send_header("Content-Security-Policy","default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.send_header("X-Content-Type-Options","nosniff")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self,*args):
            pass

    return ThreadingHTTPServer(("127.0.0.1",port),Handler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",nargs="?",default=".",type=Path)
    parser.add_argument("--thread",default=os.environ.get("CODEX_THREAD_ID"))
    parser.add_argument("--mcp",action="store_true")
    parser.add_argument("--port",default=0,type=int)
    parser.add_argument("--export",type=Path,help="Локальный снимок HTML без сервера")
    args = parser.parse_args()
    root = args.project.resolve(strict=True)
    def read(thread=args.thread):
        return snapshot(root,thread)
    if args.export:
        data = json.dumps(read(), ensure_ascii=True).replace("<",r"\u003c")
        page = html().replace("<script>", "<script>window.PLEXUS="+data+";</script><script>",1)
        with args.export.open("x", encoding="utf-8") as file:
            file.write(page)
    elif args.mcp:
        serve_mcp(read)
    else:
        with server(read, args.port, project=root) as httpd:
            print(f"http://127.0.0.1:{httpd.server_port}/",flush=True)
            httpd.serve_forever()
