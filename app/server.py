"""零依赖 HTTP 服务：静态页面 + JSON API。"""
from __future__ import annotations

import argparse
import json
import re
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from .engine import ROOT, load_rules, review_document
from . import store

SAMPLES_DIR = ROOT / "samples"
WEB_DIR = ROOT / "app" / "web"
SAMPLE_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff._-]+$")


def _sample_title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.strip().startswith("#"):
            return line.lstrip("#").strip()
    return fallback


def list_samples() -> list:
    order = {"pass": 1, "warn": 2, "fail": 3}
    items = []
    for p in SAMPLES_DIR.glob("*.md"):
        text = p.read_text(encoding="utf-8")
        prefix = p.stem.split("-")[0]
        items.append(
            {
                "id": p.stem,
                "title": _sample_title(text, p.stem),
                "tone": prefix,
                "order": order.get(prefix, 9),
            }
        )
    items.sort(key=lambda x: (x["order"], x["id"]))
    return [{"id": x["id"], "title": x["title"], "tone": x["tone"]} for x in items]


def load_sample(sample_id: str) -> Dict[str, Any]:
    if not SAMPLE_RE.match(sample_id):
        raise ValueError("非法样例编号")
    p = SAMPLES_DIR / f"{sample_id}.md"
    if not p.exists():
        raise KeyError("样例不存在")
    text = p.read_text(encoding="utf-8")
    return {"id": sample_id, "title": _sample_title(text, sample_id), "text": text}


class Handler(BaseHTTPRequestHandler):
    server_version = "ProposalReviewAgent/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # 保持终端清爽
        if "/api/" in (args[0] if args else ""):
            super().log_message(fmt, *args)

    # ---------- 响应辅助 ----------
    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, text: str, status: int = 200, content_type: str = "text/plain; charset=utf-8") -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path) -> None:
        if not path.exists():
            self._send_json({"error": "文件不存在"}, 404)
            return
        ctype = "text/html; charset=utf-8" if path.suffix == ".html" else "application/octet-stream"
        self._send_text(path.read_text(encoding="utf-8"), 200, ctype)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 2_000_000:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            raise ValueError("请求体不是合法 JSON")
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    # ---------- 路由 ----------
    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path in ("/", "/index.html"):
                self._send_file(WEB_DIR / "index.html")
                return
            if path == "/api/samples":
                self._send_json({"items": list_samples(), "rules": load_rules()["rules"], "pack": {k: load_rules()[k] for k in ("pack_name", "version", "disclaimer")}})
                return
            if path.startswith("/api/samples/"):
                sid = urllib.parse.unquote(path[len("/api/samples/"):])
                self._send_json(load_sample(sid))
                return
            if path == "/api/reviews":
                self._send_json({"items": store.list_reviews(), "stats": store.stats()})
                return
            m = re.match(r"^/api/reviews/(\d+)$", path)
            if m:
                review = store.get_review(int(m.group(1)))
                if not review:
                    self._send_json({"error": "预审记录不存在"}, 404)
                    return
                self._send_json(review)
                return
            m = re.match(r"^/api/reviews/(\d+)/export$", path)
            if m:
                pack = store.build_evidence_pack(int(m.group(1)))
                self._send_text(pack, 200, "text/markdown; charset=utf-8")
                return
            if path == "/api/audit":
                self._send_json({"items": store.get_audit()})
                return
            if path == "/api/stats":
                self._send_json(store.stats())
                return
            self._send_json({"error": "接口不存在"}, 404)
        except KeyError as e:
            self._send_json({"error": str(e).strip("'")}, 404)
        except Exception as e:  # noqa: BLE001
            self._send_json({"error": f"服务端错误：{e}"}, 500)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json()
            if path == "/api/reviews":
                sample_id = body.get("sample_id")
                text = (body.get("text") or "").strip()
                title = (body.get("title") or "").strip()
                if sample_id:
                    sample = load_sample(sample_id)
                    text = sample["text"]
                    title = title or sample["title"]
                if not text:
                    raise ValueError("请选择样例或粘贴建议书正文")
                rules = load_rules()
                result = review_document(text, rules)
                review_id = store.create_review(sample_id, title or result["title"], text, result, actor=body.get("actor") or "预审引擎")
                self._send_json(store.get_review(review_id), 201)
                return
            m = re.match(r"^/api/findings/(\d+)/action$", path)
            if m:
                res = store.act_finding(
                    int(m.group(1)),
                    str(body.get("action") or ""),
                    str(body.get("note") or ""),
                    str(body.get("actor") or "复核人"),
                )
                self._send_json(store.get_review(res["review_id"]))
                return
            m = re.match(r"^/api/reviews/(\d+)/finalize$", path)
            if m:
                res = store.finalize_review(int(m.group(1)), str(body.get("reviewer") or ""))
                data = store.get_review(res["review_id"])
                data["export_markdown"] = res["markdown"]
                self._send_json(data)
                return
            self._send_json({"error": "接口不存在"}, 404)
        except (ValueError, KeyError) as e:
            self._send_json({"error": str(e).strip("'")}, 400)
        except Exception as e:  # noqa: BLE001
            self._send_json({"error": f"服务端错误：{e}"}, 500)


def run(host: str = "127.0.0.1", port: int = 8765) -> None:
    store.init_db()
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"[proposal-review-agent] http://{host}:{port}  （Ctrl+C 退出）")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[proposal-review-agent] 已停止")
    finally:
        httpd.server_close()


def main() -> None:
    ap = argparse.ArgumentParser(description="建议书预审智能体 · 本地演示服务")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    run(args.host, args.port)


if __name__ == "__main__":
    main()
