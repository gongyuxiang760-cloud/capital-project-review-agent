"""SQLite 存储：预审记录、人工复核动作、审计日志与证据包导出。"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .engine import ROOT

DEFAULT_DB = ROOT / "var" / "review.db"


def db_path() -> Path:
    env = os.environ.get("PR_REVIEW_DB")
    return Path(env) if env else DEFAULT_DB


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    conn = _connect()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                sample_id TEXT,
                verdict TEXT NOT NULL,
                verdict_label TEXT NOT NULL,
                score INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                reviewer TEXT,
                created_at TEXT NOT NULL,
                finalized_at TEXT,
                doc_text TEXT NOT NULL,
                result_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS findings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                review_id INTEGER NOT NULL,
                rule_id TEXT NOT NULL,
                title TEXT NOT NULL,
                clause_ref TEXT NOT NULL,
                severity TEXT NOT NULL,
                message TEXT NOT NULL,
                suggestion TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                action TEXT,
                action_note TEXT,
                acted_by TEXT,
                acted_at TEXT
            );
            CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                review_id INTEGER,
                ts TEXT NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                detail TEXT NOT NULL
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def _audit(conn: sqlite3.Connection, review_id: Optional[int], actor: str, action: str, detail: str) -> None:
    conn.execute(
        "INSERT INTO audit(review_id, ts, actor, action, detail) VALUES (?,?,?,?,?)",
        (review_id, _now(), actor or "system", action, detail),
    )


def _compute_status(conn: sqlite3.Connection, review_id: int) -> str:
    rows = conn.execute("SELECT action FROM findings WHERE review_id=? AND severity='red'", (review_id,)).fetchall()
    if not rows:
        return "ready"
    return "ready" if all(r["action"] for r in rows) else "pending"


def create_review(sample_id: Optional[str], title: str, doc_text: str, result: Dict[str, Any], actor: str = "system") -> int:
    init_db()
    conn = _connect()
    try:
        cur = conn.execute(
            "INSERT INTO reviews(title, sample_id, verdict, verdict_label, score, status, created_at, doc_text, result_json) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                title,
                sample_id,
                result["verdict"],
                result["verdict_label"],
                result["score"],
                "pending",
                _now(),
                doc_text,
                json.dumps(result, ensure_ascii=False),
            ),
        )
        review_id = int(cur.lastrowid)
        for f in result["findings"]:
            conn.execute(
                "INSERT INTO findings(review_id, rule_id, title, clause_ref, severity, message, suggestion, evidence_json) VALUES (?,?,?,?,?,?,?,?)",
                (
                    review_id,
                    f["rule_id"],
                    f["title"],
                    f["clause_ref"],
                    f["severity"],
                    f["message"],
                    f["suggestion"],
                    json.dumps(f.get("evidence", []), ensure_ascii=False),
                ),
            )
        status = _compute_status(conn, review_id)
        conn.execute("UPDATE reviews SET status=? WHERE id=?", (status, review_id))
        _audit(
            conn,
            review_id,
            actor,
            "run_review",
            f"生成预审记录：{title}；结论={result['verdict_label']}；命中 {len(result['findings'])} 条（红 {result['summary']['red']} / 黄 {result['summary']['yellow']}）。",
        )
        conn.commit()
        return review_id
    finally:
        conn.close()


def _finding_row(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d["evidence"] = json.loads(d.pop("evidence_json") or "[]")
    return d


def get_review(review_id: int, with_doc: bool = False) -> Optional[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
        if not row:
            return None
        result = json.loads(row["result_json"])
        findings = [
            _finding_row(r)
            for r in conn.execute("SELECT * FROM findings WHERE review_id=? ORDER BY CASE severity WHEN 'red' THEN 0 WHEN 'yellow' THEN 1 ELSE 2 END, id", (review_id,)).fetchall()
        ]
        reds = [f for f in findings if f["severity"] == "red"]
        reviewed_reds = [f for f in reds if f["action"]]
        data = {
            "id": row["id"],
            "title": row["title"],
            "sample_id": row["sample_id"],
            "verdict": row["verdict"],
            "verdict_label": row["verdict_label"],
            "score": row["score"],
            "status": row["status"],
            "reviewer": row["reviewer"],
            "created_at": row["created_at"],
            "finalized_at": row["finalized_at"],
            "result": result,
            "findings": findings,
            "progress": {
                "red_total": len(reds),
                "red_reviewed": len(reviewed_reds),
                "all_total": len(findings),
                "all_reviewed": sum(1 for f in findings if f["action"]),
                "can_finalize": len(reviewed_reds) == len(reds),
            },
            "audit": [dict(a) for a in conn.execute("SELECT ts, actor, action, detail FROM audit WHERE review_id=? ORDER BY id DESC", (review_id,)).fetchall()],
        }
        if with_doc:
            data["doc_text"] = row["doc_text"]
        return data
    finally:
        conn.close()


def list_reviews(limit: int = 30) -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT r.id, r.title, r.sample_id, r.verdict, r.verdict_label, r.score, r.status, r.created_at, r.finalized_at, "
            "(SELECT COUNT(*) FROM findings f WHERE f.review_id=r.id) AS findings_count, "
            "(SELECT COUNT(*) FROM findings f WHERE f.review_id=r.id AND f.severity='red') AS red_count, "
            "(SELECT COUNT(*) FROM findings f WHERE f.review_id=r.id AND f.severity='yellow') AS yellow_count "
            "FROM reviews r ORDER BY r.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def act_finding(finding_id: int, action: str, note: str = "", actor: str = "复核人") -> Dict[str, Any]:
    if action not in ("accept", "reject", "override"):
        raise ValueError("复核动作只能是 accept / reject / override")
    init_db()
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM findings WHERE id=?", (finding_id,)).fetchone()
        if not row:
            raise KeyError("finding not found")
        if action == "override" and not note.strip():
            raise ValueError("标记为误报/改判时必须填写复核意见")
        conn.execute(
            "UPDATE findings SET action=?, action_note=?, acted_by=?, acted_at=? WHERE id=?",
            (action, note.strip(), actor or "复核人", _now(), finding_id),
        )
        status = _compute_status(conn, row["review_id"])
        conn.execute("UPDATE reviews SET status=? WHERE id=? AND status!='finalized'", (status, row["review_id"]))
        action_label = {"accept": "采纳", "reject": "驳回", "override": "标记误报/改判"}[action]
        _audit(
            conn,
            row["review_id"],
            actor or "复核人",
            "review_finding",
            f"{row['rule_id']} {row['title']} → {action_label}" + (f"；意见：{note.strip()}" if note.strip() else ""),
        )
        conn.commit()
        return {"finding_id": finding_id, "review_id": row["review_id"], "action": action, "status": status}
    finally:
        conn.close()


def build_evidence_pack(review_id: int) -> str:
    data = get_review(review_id, with_doc=False)
    if not data:
        raise KeyError("review not found")
    r = data["result"]
    lines: List[str] = []
    lines.append(f"# 项目建议书预审证据包 · {data['title']}")
    lines.append("")
    lines.append(f"- 预审编号：PR-{data['id']:04d}")
    lines.append(f"- 生成时间：{data['created_at']}")
    lines.append(f"- 规则包：{r['rule_pack']['name']}（{r['rule_pack']['version']}）")
    lines.append(f"- 综合结论：**{data['verdict_label']}**（合规评分 {data['score']} / 100，演示口径）")
    lines.append(f"- 规则通过：{r['summary']['checks_passed']}/{r['summary']['checks_total']}；红 {r['summary']['red']} 条 / 黄 {r['summary']['yellow']} 条")
    lines.append(f"- 复核人：{data['reviewer'] or '（归档时填写）'}")
    lines.append(f"- 归档时间：{data['finalized_at'] or '（尚未归档）'}")
    lines.append("")
    lines.append("> 本证据包由规则预审引擎生成，只做辅助初审，不替代专家终审，不自动修改正式稿。")
    lines.append("")
    lines.append("## 一、规则命中与人工复核记录")
    lines.append("")
    lines.append("| 规则 | 级别 | 结论摘要 | 证据段落 | 人工复核 | 复核意见 |")
    lines.append("|---|---|---|---|---|---|")
    action_label = {"accept": "采纳", "reject": "驳回", "override": "误报/改判"}
    for f in data["findings"]:
        refs = "、".join(f"#{e['paragraph']}" for e in f["evidence"]) or "—"
        label = action_label.get(f["action"] or "", "待复核") if f["severity"] == "red" else (action_label.get(f["action"] or "", "未处理"))
        msg = f["message"].replace("|", "\\|")
        note = (f["action_note"] or "—").replace("|", "\\|")
        lines.append(f"| {f['rule_id']} {f['title']} | {'红' if f['severity'] == 'red' else '黄'} | {msg} | {refs} | {label} | {note} |")
    lines.append("")
    lines.append("## 二、证据原文（按段落号可回查）")
    lines.append("")
    for f in data["findings"]:
        lines.append(f"### {f['rule_id']} · {f['title']}（{f['clause_ref']}）")
        lines.append("")
        lines.append(f"- 判定：**{f['message']}**")
        lines.append(f"- 建议：{f['suggestion']}")
        if f["evidence"]:
            for e in f["evidence"]:
                lines.append(f"- 证据 · 段落 #{e['paragraph']}（{e.get('section', '')}）：「{e['quote']}」")
        else:
            lines.append("- 证据：文档缺少对应章节或字段，无原文段落可引用。")
        lines.append("")
    lines.append("## 三、通过的规则")
    lines.append("")
    passed = "、".join(f"{c['rule_id']} {c['title']}" for c in r["passed_checks"]) or "无"
    lines.append(passed)
    lines.append("")
    lines.append("## 四、审计轨迹")
    lines.append("")
    for a in reversed(data["audit"]):
        lines.append(f"- {a['ts']} · {a['actor']} · {a['action']}：{a['detail']}")
    lines.append("")
    lines.append("---")
    lines.append(f"规则包声明：{r['rule_pack']['disclaimer']}")
    return "\n".join(lines)


def finalize_review(review_id: int, reviewer: str) -> Dict[str, Any]:
    if not (reviewer or "").strip():
        raise ValueError("归档必须填写复核人")
    init_db()
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
        if not row:
            raise KeyError("review not found")
        red_rows = conn.execute("SELECT action FROM findings WHERE review_id=? AND severity='red'", (review_id,)).fetchall()
        unhandled = [r for r in red_rows if not r["action"]]
        if unhandled:
            raise ValueError(f"仍有 {len(unhandled)} 条红灯发现未完成人工复核，禁止归档")
        ts = _now()
        conn.execute("UPDATE reviews SET status='finalized', reviewer=?, finalized_at=? WHERE id=?", (reviewer.strip(), ts, review_id))
        _audit(conn, review_id, reviewer.strip(), "finalize", "复核完成，生成并归档预审证据包。")
        conn.commit()
    finally:
        conn.close()
    pack = build_evidence_pack(review_id)
    pack_file = ROOT / "var" / "exports" / f"PR-{review_id:04d}-evidence.md"
    pack_file.parent.mkdir(parents=True, exist_ok=True)
    pack_file.write_text(pack, encoding="utf-8")
    return {"review_id": review_id, "status": "finalized", "markdown": pack, "file": str(pack_file)}


def stats() -> Dict[str, Any]:
    init_db()
    conn = _connect()
    try:
        total = conn.execute("SELECT COUNT(*) AS c FROM reviews").fetchone()["c"]
        finalized = conn.execute("SELECT COUNT(*) AS c FROM reviews WHERE status='finalized'").fetchone()["c"]
        by_verdict = {r["verdict"]: r["c"] for r in conn.execute("SELECT verdict, COUNT(*) AS c FROM reviews GROUP BY verdict").fetchall()}
        findings_total = conn.execute("SELECT COUNT(*) AS c FROM findings").fetchone()["c"]
        reviewed = conn.execute("SELECT COUNT(*) AS c FROM findings WHERE action IS NOT NULL").fetchone()["c"]
        audit_count = conn.execute("SELECT COUNT(*) AS c FROM audit").fetchone()["c"]
        return {
            "reviews_total": total,
            "reviews_finalized": finalized,
            "green": by_verdict.get("green", 0),
            "yellow": by_verdict.get("yellow", 0),
            "red": by_verdict.get("red", 0),
            "findings_total": findings_total,
            "findings_reviewed": reviewed,
            "audit_events": audit_count,
        }
    finally:
        conn.close()


def get_audit(limit: int = 60) -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        rows = conn.execute("SELECT a.id, a.review_id, a.ts, a.actor, a.action, a.detail FROM audit a ORDER BY a.id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
