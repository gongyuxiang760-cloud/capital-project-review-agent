"""命令行入口：serve / review / eval / samples。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .engine import ROOT, load_rules, review_document
from .eval import run_eval


def cmd_review(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.exists():
        print(f"找不到文件：{path}", file=sys.stderr)
        return 2
    raw = path.read_text(encoding="utf-8")
    result = review_document(raw, load_rules())
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    s = result["summary"]
    print(f"\n《{result['title']}》")
    print(f"综合结论：{result['verdict_label']}（{result['verdict']}）  合规评分：{result['score']}/100")
    print(f"规则通过：{s['checks_passed']}/{s['checks_total']}  红 {s['red']} 条 / 黄 {s['yellow']} 条")
    print("-" * 60)
    if not result["findings"]:
        print("未命中风险项，建议按正常流程提交人工复核。")
    for f in result["findings"]:
        tag = "红" if f["severity"] == "red" else "黄"
        print(f"[{tag}] {f['rule_id']} {f['title']}")
        print(f"    {f['message']}")
        print(f"    建议：{f['suggestion']}")
        for e in f["evidence"]:
            print(f"    证据 · 段落 #{e['paragraph']}（{e['section']}）：「{e['quote']}」")
        print()
    return 0


def cmd_samples(_: argparse.Namespace) -> int:
    for p in sorted((ROOT / "samples").glob("*.md")):
        print(p.stem)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m app", description="项目建议书预审智能体（脱敏演示）")
    sub = ap.add_subparsers(dest="cmd")

    p_review = sub.add_parser("review", help="预审一份建议书（Markdown/TXT）")
    p_review.add_argument("file")
    p_review.add_argument("--json", action="store_true", help="输出完整 JSON")
    p_review.set_defaults(func=cmd_review)

    p_eval = sub.add_parser("eval", help="运行黄金集评测")
    p_eval.set_defaults(func=lambda a: (run_eval(), 0)[1])

    p_serve = sub.add_parser("serve", help="启动本地演示服务")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.set_defaults(func=lambda a: __import__("app.server", fromlist=["run"]).run(a.host, a.port) or 0)

    p_samples = sub.add_parser("samples", help="列出内置合成样例")
    p_samples.set_defaults(func=cmd_samples)

    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        ap.print_help()
        return 0
    return args.func(args)
