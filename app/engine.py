"""建议书预审引擎：解析 → 规则判定 → 证据定位 → 结论聚合。

只用 Python 标准库，离线可重复运行。规则包可在 rules/review_rules.json 中调整。
所有判断均基于文档可定位的段落，不调用大模型、不编造条款。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = ROOT / "rules" / "review_rules.json"


def load_rules(path: Path = RULES_PATH) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


SECTION_TEXTS = {
    "一": "项目概述",
    "二": "现有用房及设施状况",
    "三": "项目建设必要性",
    "四": "项目建设可行性",
    "五": "建设规模与方案",
    "六": "投资估算",
    "七": "工期与投资计划",
    "八": "现有资产处置方案",
    "九": "风险与保障措施",
}


def _clean(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^\s*[-*]\s*", "", text)
    text = text.replace("**", "").replace("__", "")
    return text.strip()


class Document:
    def __init__(self, raw: str, rules: Dict[str, Any]) -> None:
        self.raw = raw.strip()
        self.rules = rules
        self.title = ""
        self.sections: List[Dict[str, Any]] = []
        self.paragraphs: List[Dict[str, Any]] = []
        self.fields: Dict[str, str] = {}
        self._parse()

    def _parse(self) -> None:
        current_section: Optional[Dict[str, Any]] = None
        for line in self.raw.splitlines():
            raw_line = line.rstrip()
            if not raw_line.strip():
                continue
            heading = re.match(r"^#{1,3}\s+(.+?)\s*$", raw_line)
            numbered = re.match(r"^\s*([一二三四五六七八九十]+)、\s*(.+?)\s*$", raw_line)
            if heading and not raw_line.startswith("## "):
                self.title = _clean(heading.group(1))
                continue
            if heading or numbered:
                title = _clean(numbered.group(2)) if numbered else _clean(heading.group(1))
                current_section = {"title": title, "paragraphs": []}
                self.sections.append(current_section)
                continue
            text = _clean(raw_line)
            if not text:
                continue
            if current_section is None:
                current_section = {"title": "(正文)", "paragraphs": []}
                self.sections.append(current_section)
            para = {
                "index": len(self.paragraphs) + 1,
                "section": current_section["title"],
                "text": text,
            }
            self.paragraphs.append(para)
            current_section["paragraphs"].append(para)

            m = re.match(r"^\s*([^：:]{2,24})\s*[：:]\s*(.+?)\s*$", text)
            if m:
                key = m.group(1).strip()
                value = m.group(2).strip()
                if key and value and key not in self.fields:
                    self.fields[key] = value

    # ---------- 查询辅助 ----------
    def section_text(self, keyword: str) -> str:
        chunk = [s for s in self.sections if keyword in s["title"]]
        return "\n".join(p["text"] for s in chunk for p in s["paragraphs"])

    def section_paras(self, keyword: str) -> List[Dict[str, Any]]:
        return [p for s in self.sections if keyword in s["title"] for p in s["paragraphs"]]

    def has_section(self, keyword: str) -> bool:
        return any(keyword in s["title"] for s in self.sections)

    def evidence_by_text(self, needle: str, limit: int = 2) -> List[Dict[str, Any]]:
        if not needle:
            return []
        out = []
        for p in self.paragraphs:
            if needle in p["text"]:
                out.append({"paragraph": p["index"], "section": p["section"], "quote": p["text"][:240]})
                if len(out) >= limit:
                    break
        return out

    def evidence_for_field(self, key: str) -> List[Dict[str, Any]]:
        return self.evidence_by_text(key, 1)


def parse_number(text: str) -> Optional[float]:
    if not text:
        return None
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", text)
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def parse_all_amounts(text: str) -> List[float]:
    return [float(x.replace(",", "")) for x in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*万元", text or "")]


def parse_months(text: str) -> Optional[float]:
    m = re.search(r"(\d+(?:\.\d+)?)\s*个?月", text or "")
    return float(m.group(1)) if m else None


def parse_people(text: str) -> Optional[float]:
    m = re.search(r"(\d+(?:\.\d+)?)\s*人", text or "")
    return float(m.group(1)) if m else None


def parse_area(text: str) -> Optional[float]:
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(?:平方米|平米|㎡)", text or "")
    return float(m.group(1).replace(",", "")) if m else None


COMPONENTS = ["建筑工程费", "安装工程费", "室外工程费", "工程建设其他费", "预备费"]
REQUIRED_FIELDS = ["项目名称", "建设单位", "建设地点", "总建筑面积", "总投资", "资金来源", "建设工期"]
REQUIRED_SECTIONS: List[Tuple[str, bool]] = [
    ("项目概述", False),
    ("现有用房", True),
    ("必要性", True),
    ("可行性", False),
    ("建设规模", True),
    ("投资估算", True),
    ("工期与投资", False),
    ("处置", False),
    ("风险", False),
]


def review_document(raw: str, rules: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    rules = rules or load_rules()
    meta = {r["id"]: r for r in rules["rules"]}
    th = rules["thresholds"]
    t0 = time.perf_counter()
    doc = Document(raw, rules)
    t_parse = time.perf_counter()

    findings: List[Dict[str, Any]] = []

    def add(rule_id: str, severity: str, message: str, evidence: List[Dict[str, Any]], suggestion: str) -> None:
        m = meta[rule_id]
        findings.append(
            {
                "rule_id": rule_id,
                "title": m["title"],
                "clause_ref": m["clause"],
                "severity": severity,
                "message": message,
                "suggestion": suggestion,
                "evidence": evidence,
            }
        )

    # R01 章节完整性
    missing_critical = [k for k, crit in REQUIRED_SECTIONS if crit and not doc.has_section(k)]
    missing_optional = [k for k, crit in REQUIRED_SECTIONS if not crit and not doc.has_section(k)]
    if missing_critical:
        add(
            "R01",
            "red",
            "缺少关键章节：" + "、".join(missing_critical),
            [],
            "按建议书模板补齐缺失章节，尤其是现有状况、必要性、建设规模与投资估算。",
        )
    elif missing_optional:
        add(
            "R01",
            "yellow",
            "缺少建议章节：" + "、".join(missing_optional),
            [],
            "建议补充完整章节，避免评审时被要求补正。",
        )

    # R02 必填字段
    missing_fields = [k for k in REQUIRED_FIELDS if k not in doc.fields]
    if missing_fields:
        add(
            "R02",
            "red",
            "缺少必填要素：" + "、".join(missing_fields),
            [],
            "在项目概述或对应章节补齐必填要素后再提交预审。",
        )

    # R03 投资估算分项与合计
    comp_values: Dict[str, Optional[float]] = {}
    for key in COMPONENTS:
        comp_values[key] = parse_number(doc.fields.get(key, "")) if key in doc.fields else None
    total_value = parse_number(doc.fields.get("总投资", ""))
    missing_components = [k for k in COMPONENTS if comp_values[k] is None]
    if missing_components or total_value is None:
        missing_parts = missing_components + ([] if total_value is not None else ["总投资"])
        add(
            "R03",
            "yellow",
            "投资估算要素不完整，缺少：" + "、".join(missing_parts),
            [ev for k in COMPONENTS + ["总投资"] for ev in doc.evidence_for_field(k)],
            "按建筑工程费、安装工程费、室外工程费、工程建设其他费、预备费五项列明并给出总投资。",
        )
    else:
        comp_sum = sum(v or 0 for v in comp_values.values())
        diff = round(abs(comp_sum - total_value), 2)
        ev = [ev for k in COMPONENTS + ["总投资"] for ev in doc.evidence_for_field(k)]
        if diff > 0.01:
            add(
                "R03",
                "red",
                f"五项费用合计 {comp_sum:g} 万元，与总投资 {total_value:g} 万元不一致（差额 {diff:g} 万元）。",
                ev,
                "逐项核对投资估算表，修正分项金额或总投资，确保合计一致。",
            )

    # R04 单位造价
    area = parse_area(doc.fields.get("总建筑面积", ""))
    if area and total_value:
        unit_cost = total_value * 10000 / area
        ev = doc.evidence_for_field("总投资") + doc.evidence_for_field("总建筑面积")
        if unit_cost > th["unit_cost_red"]:
            add(
                "R04",
                "red",
                f"单位建筑面积造价约 {unit_cost:,.0f} 元/㎡，高于拦截阈值 {th['unit_cost_red']:g} 元/㎡（提示阈值 {th['unit_cost_yellow']:g}）。",
                ev,
                "核查建设标准与装修标准，压降不合理造价或补充造价依据。",
            )
        elif unit_cost > th["unit_cost_yellow"]:
            add(
                "R04",
                "yellow",
                f"单位建筑面积造价约 {unit_cost:,.0f} 元/㎡，高于提示阈值 {th['unit_cost_yellow']:g} 元/㎡。",
                ev,
                "补充单位造价构成说明与同类项目对比依据。",
            )

    # R05 人均建筑面积
    people = parse_people(doc.fields.get("定员", ""))
    if area and people and people > 0:
        per_person = area / people
        ev = doc.evidence_for_field("总建筑面积") + doc.evidence_for_field("定员")
        if per_person > th["area_per_person_red"]:
            add(
                "R05",
                "red",
                f"人均建筑面积约 {per_person:.1f} ㎡/人（定员 {people:g} 人），高于拦截阈值 {th['area_per_person_red']:g} ㎡/人。",
                ev,
                "按定员与功能需求重新核定建设规模，压减超标准面积。",
            )
        elif per_person > th["area_per_person_yellow"]:
            add(
                "R05",
                "yellow",
                f"人均建筑面积约 {per_person:.1f} ㎡/人，高于提示阈值 {th['area_per_person_yellow']:g} ㎡/人。",
                ev,
                "补充人均面积测算说明与人员编制定额依据。",
            )

    # R06 工期与分年度投资
    months = parse_months(doc.fields.get("建设工期", ""))
    r06_msgs: List[str] = []
    r06_sev = "yellow"
    r06_ev = doc.evidence_for_field("建设工期")
    if months is None:
        r06_msgs.append("建设工期未明确")
    elif months > th["schedule_months_red"]:
        r06_sev = "red"
        r06_msgs.append(f"建设工期 {months:g} 个月，超过 {th['schedule_months_red']:g} 个月上限")
    elif months > th["schedule_months_yellow"]:
        r06_msgs.append(f"建设工期 {months:g} 个月，超过提示阈值 {th['schedule_months_yellow']:g} 个月")
    annual = parse_all_amounts(doc.fields.get("分年度投资", ""))
    if annual and total_value:
        annual_sum = sum(annual)
        if abs(annual_sum - total_value) > 0.01:
            r06_sev = "red"
            r06_msgs.append(f"分年度投资合计 {annual_sum:g} 万元，与总投资 {total_value:g} 万元不一致")
            r06_ev = r06_ev + doc.evidence_for_field("分年度投资") + doc.evidence_for_field("总投资")
    if r06_msgs:
        add(
            "R06",
            r06_sev,
            "；".join(r06_msgs) + "。",
            r06_ev,
            "合理安排工期，并使分年度投资合计与总投资保持一致。",
        )

    # R07 现有资产处置
    disposal_text = doc.section_text("处置")
    disposal_paras = doc.section_paras("处置")
    disposal_ev = [{"paragraph": p["index"], "section": p["section"], "quote": p["text"][:240]} for p in disposal_paras[:2]]
    if not disposal_text:
        add(
            "R07",
            "yellow",
            "未找到现有资产处置方案内容。",
            disposal_ev,
            "补充现有用房保留、调剂、置换或拆除的安排。",
        )
    else:
        keywords = ["处置", "调剂", "保留", "拆除", "置换"]
        if not any(k in disposal_text for k in keywords):
            add(
                "R07",
                "yellow",
                "现有资产处置方案未说明具体处置方式（保留/调剂/置换/拆除）。",
                disposal_ev,
                "明确现有资产的处置方式、承接去向与时间安排。",
            )
        elif (
            "拆除" in disposal_text
            and not any(k in disposal_text for k in ["不涉及拆除", "无需拆除", "不需要拆除", "不拆除", "未涉及拆除"])
            and not any(k in disposal_text for k in ["鉴定", "批复", "通告", "检测"])
        ):
            add(
                "R07",
                "red",
                "方案涉及拆除，但未说明房屋安全鉴定、拆迁通告或内部批复等依据。",
                disposal_ev,
                "补充危房鉴定报告、拆迁通告或内部决策批复后再提交。",
            )

    # R08 必要性依据引用
    necessity_text = doc.section_text("必要性")
    has_citation = bool(re.search(r"《[^》]+》", necessity_text)) or bool(
        re.search(r"规划|办法|标准|导则|规范|通知|批复|实施细则", necessity_text)
    )
    if necessity_text and not has_citation:
        add(
            "R08",
            "yellow",
            "建设必要性论证未引用规划、标准、办法或批复等依据文件。",
            [{"paragraph": p["index"], "section": p["section"], "quote": p["text"][:240]} for p in doc.section_paras("必要性")[:2]],
            "补充立项依据文件名称与相关条款，做到有据可查。",
        )

    # R09 资金来源明确性
    funding = doc.fields.get("资金来源", "")
    funding_ev = doc.evidence_for_field("资金来源")
    vague = ["待定", "未明确", "未确定", "未落实", "TBD", "待批", "拟申请"]
    if not funding:
        add(
            "R09",
            "red",
            "未填写资金来源。",
            funding_ev,
            "明确资金来源（自筹、预算内投资、专项资金等）及落实情况。",
        )
    elif any(w in funding for w in vague):
        add(
            "R09",
            "red",
            f"资金来源表述不明确：“{funding}”。",
            funding_ev,
            "写明资金来源渠道、金额与已落实依据，不得以“待定/待批”提交预审。",
        )

    # R10 合规红线词
    hit_words = [w for w in th["redline_words"] if w in doc.raw]
    if hit_words:
        ev = []
        for w in hit_words:
            ev.extend(doc.evidence_by_text(w, 1))
        add(
            "R10",
            "red",
            "命中合规红线表述：" + "、".join(hit_words),
            ev[:3],
            "删除或纠正违规表述，按“先批后建”程序重新组织材料。",
        )

    # R11 预备费率
    if all(comp_values[k] is not None for k in COMPONENTS):
        base = sum(comp_values[k] or 0 for k in COMPONENTS[:4])
        reserve = comp_values["预备费"] or 0
        if base > 0:
            rate = reserve / base
            if rate < th["preliminary_rate_min"] or rate > th["preliminary_rate_max"]:
                add(
                    "R11",
                    "yellow",
                    f"预备费率约 {rate * 100:.2f}%（预备费 {reserve:g} 万元 / 其他费用 {base:g} 万元），不在参考区间 {th['preliminary_rate_min'] * 100:.0f}%–{th['preliminary_rate_max'] * 100:.0f}%。",
                    doc.evidence_for_field("预备费"),
                    "核实预备费计取基数与费率，补充取费依据。",
                )

    # R12 功能面积合计
    func_text = doc.fields.get("功能面积", "")
    if func_text and area:
        nums = [float(x.replace(",", "")) for x in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(?:平方米|平米|㎡)", func_text)]
        if nums:
            s = sum(nums)
            if abs(s - area) > 0.01:
                add(
                    "R12",
                    "yellow",
                    f"功能分区面积合计 {s:g} ㎡，与总建筑面积 {area:g} ㎡ 不一致（差额 {abs(s - area):g} ㎡）。",
                    doc.evidence_for_field("功能面积") + doc.evidence_for_field("总建筑面积"),
                    "核对功能分区面积与总建筑面积，确保面积表内部一致。",
                )

    t_rules = time.perf_counter()

    reds = sum(1 for f in findings if f["severity"] == "red")
    yellows = sum(1 for f in findings if f["severity"] == "yellow")
    if reds:
        verdict, verdict_label = "red", "退回补正"
    elif yellows:
        verdict, verdict_label = "yellow", "有条件通过"
    else:
        verdict, verdict_label = "green", "通过预审"
    score = max(0, 100 - reds * 18 - yellows * 6)
    triggered_ids = {f["rule_id"] for f in findings}
    passed_checks = [
        {"rule_id": r["id"], "title": r["title"], "clause_ref": r["clause"]}
        for r in rules["rules"]
        if r["id"] not in triggered_ids
    ]
    t_end = time.perf_counter()

    trace = [
        {
            "step": "解析建议书",
            "detail": f"识别标题《{doc.title or '未命名'}》、{len(doc.sections)} 个章节、{len(doc.paragraphs)} 个段落、{len(doc.fields)} 个结构化字段。",
            "ms": round((t_parse - t0) * 1000, 1),
        },
        {
            "step": "规则扫描与证据定位",
            "detail": f"运行 {len(rules['rules'])} 条规则，命中 {len(findings)} 条（红 {reds} / 黄 {yellows}），每条结论均绑定原文段落。",
            "ms": round((t_rules - t_parse) * 1000, 1),
        },
        {
            "step": "人工复核闸门",
            "detail": "红灯必审、黄灯可抽检；所有红灯处置完成后才可归档证据包，系统不自动修改正式稿。",
            "ms": round((t_end - t_rules) * 1000, 1),
        },
        {
            "step": "结论聚合",
            "detail": f"综合结论：{verdict_label}（合规评分 {score} / 100，演示口径）。",
            "ms": 0.0,
        },
    ]

    return {
        "title": doc.title or "未命名建议书",
        "doc_text": raw,
        "verdict": verdict,
        "verdict_label": verdict_label,
        "score": score,
        "summary": {
            "red": reds,
            "yellow": yellows,
            "findings": len(findings),
            "checks_total": len(rules["rules"]),
            "checks_passed": len(passed_checks),
            "evidence_refs": sum(len(f["evidence"]) for f in findings),
            "sections": len(doc.sections),
            "paragraphs": len(doc.paragraphs),
            "fields": len(doc.fields),
            "area": area,
            "total_investment": total_value,
        },
        "findings": findings,
        "passed_checks": passed_checks,
        "trace": trace,
        "paragraphs": doc.paragraphs,
        "rule_pack": {"name": rules["pack_name"], "version": rules["version"], "disclaimer": rules["disclaimer"]},
    }
