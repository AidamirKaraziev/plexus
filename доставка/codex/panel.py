"""Read-only local panel and stdio MCP Apps adapter. Never accept paths from tools."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
from pathlib import Path
import sys
from urllib.parse import urlsplit

from state import HERE, VERSION, snapshot

URI = "ui://plexus/project.html"
MIME = "text/html;profile=mcp-app"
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


def server(read, port=0):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path).path
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}" or self.headers.get("Sec-Fetch-Site") == "cross-site":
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
            data = body.encode()
            self.send_response(200)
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
        with server(read,args.port) as httpd:
            print(f"http://127.0.0.1:{httpd.server_port}/",flush=True)
            httpd.serve_forever()
