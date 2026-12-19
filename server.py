"""Loopback-only control surface for the local Nexus work queue."""
import argparse
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import sys
import threading
import time
import urllib.request
from urllib.parse import parse_qs, quote

from board import Board
import attachments
from notion_sync import Notion
import pipeline as p
from project_setup import PreviewChanged

PORT = 47831
SITE = p.PROJECT / "web"
RESOURCES = {"/": ("index.html", "text/html"), "/app.css": ("app.css", "text/css"),
             "/onboarding.css": ("onboarding.css","text/css"), "/onboarding.js": ("onboarding.js","text/javascript"),
             "/attachments.js": ("attachments.js", "text/javascript"),
             "/app.js": ("app.js", "text/javascript"), "/mark.svg": ("mark.svg", "image/svg+xml")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, body, code=200, mime="application/json", filename=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime if filename else mime + "; charset=utf-8")
        if filename:
            disposition = "inline" if mime.startswith("image/") else "attachment"
            self.send_header("Content-Disposition", disposition+"; filename*=UTF-8''"+quote(filename,safe=""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy","same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; sandbox" if filename else
                         "default-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            return self.send({}, 403)
        path = self.path.split("?")[0]
        match = attachments.FILE_ROUTE.fullmatch(path)
        if match:
            if self.headers.get("Sec-Fetch-Site") != "same-origin" and self.headers.get("X-Nexus") != "board":
                return self.send({},403)
            board = self.server.board
            job_id, key = match.groups()
            with board.lock:
                job = board.jobs.get(job_id, {})
                home = board.home
                files = job.get("attachments", [])
                meta = next((item for item in files if item["id"] == key), None)
                if not meta:
                    meta = next((item for item in attachments.review_files(home, job) if item["id"] == key), None)
                    if meta:
                        home = attachments.review_folder(home, job)
            if not meta:
                return self.send({},404)
            try:
                content = attachments.read(home, meta)
            except p.Invalid as exc:
                return self.send({"error":str(exc)},404)
            return self.send(content, mime=meta["type"], filename=meta["name"])
        if path in RESOURCES:
            name, mime = RESOURCES[path]
            return self.send((SITE/name).read_bytes(), mime=mime)
        if path == "/health":
            return self.send({"app": "nexus-devops", "pid":os.getpid(), "conversationMode":"per-job"})
        if path == "/api/state" and self.headers.get("X-Nexus") == "board":
            view = self.server.board.view()
            for job in view["jobs"]:
                if job.get("kind") == "nexus" and (shots := attachments.review_files(self.server.board.home, job)):
                    job["reviewShots"] = shots
            return self.send({**view, "csrf":self.server.secret, "demo":self.server.demo})
        if path.startswith("/api/history/"):
            if self.headers.get("X-Nexus") != "board":
                return self.send({}, 403)
            query = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "", keep_blank_values=True)
            one = lambda key, default="": query.get(key, [default])[0]
            try:
                board = self.server.board
                if path == "/api/history/search":
                    return self.send(board.history_search(one("project"), one("q"), one("path"), one("ref"), one("limit", "30")))
                if path == "/api/history/file":
                    return self.send(board.history_file(one("project"), one("source", "project"), one("sha"), one("path")))
                if path == "/api/history/compare":
                    return self.send(board.history_compare(
                        one("project"), one("fromSource", "project"), one("from"),
                        one("toSource", "project"), one("to"), one("path")))
            except (p.Invalid, ValueError, TypeError, OSError) as exc:
                return self.send({"error": p.clean(str(exc))[:650]}, 400)
            return self.send({}, 404)
        return self.send({},404)

    def do_POST(self):
        if (self.path != "/api/change" or self.headers.get("Host") != self.server.host or
                self.headers.get("Origin") != "http://"+self.server.host or
                self.headers.get_content_type() != "application/json" or
                not secrets.compare_digest(self.headers.get("X-Nexus", ""), self.server.secret)):
            return self.send({"error":"连接已更新，请刷新工作台"},403)
        try:
            length = int(self.headers.get("Content-Length",0))
            if not 0 < length <= attachments.MAX_BODY:
                raise p.Invalid("输入过长，请将每次上传的附件控制在 20 MB 以内")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise p.Invalid("无效请求")
            if length > 50000 and (not data.get("attachments") or
                    len(json.dumps({k:v for k,v in data.items() if k != "attachments"},
                                   ensure_ascii=False).encode()) > 50000):
                raise p.Invalid("输入过长")
            if data.get("action") == "reviewShots":
                board = self.server.board
                with board.lock:
                    job = board.jobs.get(data.get("id"), {})
                    if (self.server.demo or not board.target or not job or job["rev"] != data.get("rev")
                            or job["id"] in board.running or job["id"] in board.purging
                            or p.verify(board.target) != job.get("checksum")):
                        raise p.Invalid("请核对当前安装的待验收版本")
                    count = attachments.save_review(board.home, job, board.local, data.get("sha"), data.get("attachments"))
                return self.send({"saved": count})
            if data.get("action") == "release" and self.server.demo:
                raise p.Invalid("演练环境不允许推送")
            return self.send(self.server.board.change(data))
        except PreviewChanged as exc:
            return self.send({"error":str(exc), "code":"previewChanged", "current":exc.current},409)
        except (p.Invalid, ValueError, TypeError, OSError) as exc:
            return self.send({"error":p.clean(str(exc))[:650]},409)


def serve(home, port):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    lockfile = (home/"queue.lock").open("a")
    fcntl.flock(lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
    server = ThreadingHTTPServer(("127.0.0.1",port), Handler)
    server.host = f"127.0.0.1:{port}"
    server.demo = home != p.DATA
    server.secret = secrets.token_hex(24)
    board = server.board = Board(home, sync_remote=not server.demo)
    if not server.demo:
        board.notion = Notion(board)
        threading.Thread(target=board.notion.loop, name="notion", daemon=True).start()
    threading.Thread(target=board.loop, name="scheduler", daemon=True).start()

    def stop(*args):
        with board.lock:
            board.cfg["pause"] = True
            if board.distribution.busy and not board.distribution.state.get("locked"):
                board.distribution.stop.set()
            for cancel in [*board.running.values(), *board.chat_sync.values()]:
                cancel.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(f"http://{server.host}", flush=True)
    server.serve_forever()
    for _ in range(60):
        if not board.running and not board.chat_sync and not board.distribution.busy:
            break
        time.sleep(0.1)
    server.server_close()


if __name__ == "__main__":
    os.umask(0o077)
    args = argparse.ArgumentParser()
    args.add_argument("--port",default=PORT,type=int)
    args.add_argument("--demo-dir",type=Path)
    opts = args.parse_args()
    serve(opts.demo_dir or p.DATA, opts.port)

