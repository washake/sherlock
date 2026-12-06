"""Local web UI for Sherlock.

The server listens on 127.0.0.1 only. Searching uses the local site lists.
Comparing with the upstream manifest is a separate action.
"""
from __future__ import annotations

import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from sherlock_project.manifests import (
    CHINA_MANIFEST_PATH,
    LOCAL_MANIFEST_PATH,
    diff_manifests,
    fetch_remote_manifest,
    format_manifest_diff,
    load_manifest,
    local_catalog,
    write_local_manifest,
)
from sherlock_project.notify import QueryNotify
from sherlock_project.result import QueryStatus
from sherlock_project.sherlock import (
    check_for_parameter,
    multiple_usernames,
    sherlock,
)
from sherlock_project.sites import SitesInformation

PAGE = (Path(__file__).resolve().parent / "resources" / "web.html").read_text(encoding="utf-8")
SEARCH_LOCK = threading.Lock()
MAX_USERNAMES = 5
PROXY_RE = re.compile(r"^(https?|socks5h?)://\S+$", re.IGNORECASE)

STATUS_LABELS = {
    QueryStatus.CLAIMED: "找到",
    QueryStatus.AVAILABLE: "没有",
    QueryStatus.UNKNOWN: "出错",
    QueryStatus.ILLEGAL: "用户名格式不符",
    QueryStatus.WAF: "被拦截",
}


def expand_usernames(raw_names: list[str]) -> list[str]:
    names: list[str] = []
    for name in raw_names:
        if check_for_parameter(name):
            names.extend(multiple_usernames(name))
        else:
            names.append(name)
    return names


def prepare_site_data(
    *,
    scope: str,
    selected: list[str],
    include_nsfw: bool,
    skip_exclusions: bool,
) -> dict:
    if scope == "china":
        sites = SitesInformation(str(CHINA_MANIFEST_PATH), honor_exclusions=False)
    else:
        sites = SitesInformation(
            str(LOCAL_MANIFEST_PATH),
            honor_exclusions=not skip_exclusions,
            do_not_exclude=selected,
        )
        if CHINA_MANIFEST_PATH.is_file():
            china = SitesInformation(str(CHINA_MANIFEST_PATH), honor_exclusions=False)
            sites.add_sites(china)

    if not include_nsfw:
        sites.remove_nsfw_sites(do_not_remove=selected)

    site_data_all = {site.name: dict(site.information) for site in sites}
    if scope != "pick":
        return site_data_all

    wanted = {name.casefold() for name in selected}
    return {
        name: info
        for name, info in site_data_all.items()
        if name.casefold() in wanted
    }


def run_search(payload: dict) -> dict:
    raw_names = payload.get("usernames") or []
    if isinstance(raw_names, str):
        raw_names = raw_names.split()
    usernames = [str(name).strip() for name in raw_names if str(name).strip()]
    if not usernames:
        raise ValueError("请填写至少一个用户名。")
    if len(usernames) > MAX_USERNAMES:
        raise ValueError(f"一次最多搜索 {MAX_USERNAMES} 个用户名。")
    for name in usernames:
        if len(name) > 64 or any(char in name for char in "\r\n\t"):
            raise ValueError(f"用户名不合法：{name}")

    try:
        timeout = float(payload.get("timeout") or 15)
    except (TypeError, ValueError):
        raise ValueError("超时必须是数字。")
    if not 3 <= timeout <= 60:
        raise ValueError("超时需要在 3 到 60 秒之间。")

    proxy = str(payload.get("proxy") or "").strip() or None
    if proxy and not PROXY_RE.match(proxy):
        raise ValueError("代理需要以 http://、https:// 或 socks5:// 开头。")

    scope = payload.get("scope") or "china"
    if scope not in {"china", "all", "pick"}:
        raise ValueError("搜索范围不正确。")
    selected = [str(name) for name in (payload.get("sites") or [])]
    if scope == "pick" and not selected:
        raise ValueError("请至少勾选一个站点。")

    if not SEARCH_LOCK.acquire(blocking=False):
        raise ValueError("已有一次搜索在进行，请等它结束后再试。")
    try:
        site_data = prepare_site_data(
            scope=scope,
            selected=selected,
            include_nsfw=bool(payload.get("nsfw")),
            skip_exclusions=bool(payload.get("skip_exclusions", True)),
        )
        if not site_data:
            raise ValueError("没有可搜索的站点。")

        show_all = bool(payload.get("show_all"))
        grouped = []
        for username in expand_usernames(usernames):
            found = sherlock(
                username,
                {name: dict(info) for name, info in site_data.items()},
                QueryNotify(),
                proxy=proxy,
                timeout=int(timeout) if timeout.is_integer() else timeout,
            )
            rows = []
            for site_name, info in found.items():
                result = info["status"]
                if not show_all and result.status != QueryStatus.CLAIMED:
                    continue
                seconds = None
                if result.query_time is not None:
                    seconds = round(result.query_time, 2)
                rows.append({
                    "site": site_name,
                    "url": info.get("url_user") or "",
                    "status": result.status.value,
                    "label": STATUS_LABELS.get(result.status, result.status.value),
                    "seconds": seconds,
                    "context": result.context,
                })
            rows.sort(key=lambda row: (row["status"] != "Claimed", row["site"].lower()))
            grouped.append({
                "username": username,
                "checked": len(found),
                "rows": rows,
            })
        return {"ok": True, "groups": grouped, "site_count": len(site_data)}
    finally:
        SEARCH_LOCK.release()


def run_sync(update: bool) -> dict:
    remote_sites = fetch_remote_manifest()
    local_sites = load_manifest(LOCAL_MANIFEST_PATH)
    added, removed, changed = diff_manifests(local_sites, remote_sites)
    if update:
        write_local_manifest(remote_sites)
    return {
        "ok": True,
        "report": format_manifest_diff(added, removed, changed, verbose=True),
        "added": added,
        "removed": removed,
        "changed": changed,
        "updated": update,
        "remote_count": len(remote_sites),
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in {"/", "/index.html"}:
            body = PAGE.encode("utf-8")
            self._send(200, "text/html; charset=utf-8", body)
            return
        if path == "/api/sites":
            rows = local_catalog()
            payload = {
                "sites": rows,
                "china_count": sum(1 for row in rows if row["china"]),
                "total": len(rows),
            }
            self._send_json(200, payload)
            return
        self._send_json(404, {"ok": False, "error": "没有这个页面。"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            payload = self._read_json()
        except ValueError as error:
            self._send_json(400, {"ok": False, "error": str(error)})
            return
        try:
            if path == "/api/search":
                self._send_json(200, run_search(payload))
                return
            if path == "/api/sync":
                self._send_json(200, run_sync(bool(payload.get("update"))))
                return
        except ValueError as error:
            self._send_json(400, {"ok": False, "error": str(error)})
            return
        except Exception as error:
            self._send_json(500, {"ok": False, "error": str(error)})
            return
        self._send_json(404, {"ok": False, "error": "没有这个接口。"})

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 1_000_000:
            raise ValueError("请求太大。")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            raise ValueError("请求不是合法的 JSON。")
        if not isinstance(data, dict):
            raise ValueError("请求格式不正确。")
        return data

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, "application/json; charset=utf-8", body)


def main() -> None:
    host = "127.0.0.1"
    port = 8765
    if len(sys.argv) > 1:
        port = int(sys.argv[1])
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Sherlock 网页已在本机启动： http://{host}:{port}", flush=True)
    print("只监听这台电脑，不对外网开放。按 Ctrl+C 停止。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
