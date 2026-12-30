"""黄金集评测：判定结论、规则命中与证据引用完整率。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from .engine import ROOT, load_rules, review_document

GOLDEN_PATH = ROOT / "eval" / "golden.json"


def run_eval(verbose: bool = True) -> Dict[str, Any]:
    rules = load_rules()
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    cases = golden["cases"]
    results: List[Dict[str, Any]] = []
    total_assertions = 0
    passed_assertions = 0

    tp = fp = fn = 0  # rule-level micro precision / recall
    for case in cases:
        raw = (ROOT / case["file"]).read_text(encoding="utf-8")
        out = review_document(raw, rules)
        got_rules = [f["rule_id"] for f in out["findings"]]
        expected_rules = case["expected_rules"]
        verdict_ok = out["verdict"] == case["expected_verdict"]
        missing = [r for r in expected_rules if r not in got_rules]
        extra = [r for r in got_rules if r not in expected_rules]
        rules_ok = not missing and not extra
        # 缺项类规则（章节/字段缺失）无法回指原文段落，其余命中必须带段落证据
        evidence_ok = all(
            bool(f["evidence"]) for f in out["findings"] if f["rule_id"] not in ("R01", "R02", "R09")
        )
        checks = [
            {"name": "综合结论", "ok": verdict_ok, "expected": case["expected_verdict"], "got": out["verdict"]},
            {"name": "规则命中", "ok": rules_ok, "expected": ",".join(expected_rules) or "无", "got": ",".join(got_rules) or "无"},
            {"name": "证据可回原文", "ok": evidence_ok, "expected": "可定位类命中均带段落引用", "got": "全部有" if evidence_ok else "存在空证据"},
        ]
        for c in checks:
            total_assertions += 1
            if c["ok"]:
                passed_assertions += 1
        tp += len([r for r in got_rules if r in expected_rules])
        fp += len([r for r in got_rules if r not in expected_rules])
        fn += len([r for r in expected_rules if r not in got_rules])
        results.append(
            {
                "id": case["id"],
                "file": case["file"],
                "verdict": out["verdict"],
                "expected_verdict": case["expected_verdict"],
                "got_rules": got_rules,
                "expected_rules": expected_rules,
                "passed": verdict_ok and rules_ok and evidence_ok,
                "checks": checks,
                "score": out["score"],
                "findings": out["findings"],
            }
        )
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    report = {
        "cases": len(cases),
        "cases_passed": sum(1 for r in results if r["passed"]),
        "assertions_passed": passed_assertions,
        "assertions_total": total_assertions,
        "accuracy": passed_assertions / total_assertions if total_assertions else 0.0,
        "rule_precision": precision,
        "rule_recall": recall,
        "rule_f1": f1,
        "results": results,
    }
    if verbose:
        print("=" * 68)
        for r in results:
            status = "PASS" if r["passed"] else "FAIL"
            print(f"{status}  {r['id']:<8} 结论={r['verdict']:<6} 期望={r['expected_verdict']:<6} 命中={','.join(r['got_rules']) or '无'}")
            for c in r["checks"]:
                if not c["ok"]:
                    print(f"      └ {c['name']} 期望={c['expected']} 实际={c['got']}")
        print("-" * 68)
        print(f"用例通过：{report['cases_passed']}/{report['cases']}")
        print(f"断言通过：{report['assertions_passed']}/{report['assertions_total']}  ({report['accuracy']*100:.2f}%)")
        print(f"规则命中 P={precision*100:.2f}%  R={recall*100:.2f}%  F1={f1*100:.2f}%")
        print("=" * 68)
    return report


if __name__ == "__main__":
    run_eval()
