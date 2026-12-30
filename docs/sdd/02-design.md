# 设计基线｜项目建议书预审智能体 V1.0

## 架构
- 后端：Python 3.9+ 标准库 `http.server` + `sqlite3`。
- 前端：单页 `app/web/index.html`，零外部依赖、无 CDN。
- 引擎：`app/engine.py` 做解析、12 条规则、证据定位、结论聚合；`app/store.py` 做记录/复核动作/审计/证据包。
- 规则包：`rules/review_rules.json` 独立可改，页面显示免责声明。

## 数据模型
- reviews：标题、样例句柄、结论、评分、状态（pending/ready/finalized）、复核人、文档原文、结果 JSON。
- findings：规则、级别、结论、建议、证据 JSON、复核动作/意见/人/时间。
- audit：预审、复核、归档事件流水。

## API
- `GET /api/samples`、`GET /api/samples/<id>`
- `POST /api/reviews`（样例 ID 或自定义文本）
- `GET /api/reviews`、`GET /api/reviews/<id>`
- `POST /api/findings/<id>/action`（accept/reject/override）
- `POST /api/reviews/<id>/finalize`（红灯必审 + 复核人非空 → 生成证据包）
- `GET /api/reviews/<id>/export`、`GET /api/audit`、`GET /api/stats`

## 设计决策
- DD-1：规则判定与人工复核分离，对外动作永远由人确认（HITL）。
- DD-2：证据必须绑定段落号与原文摘录；缺项类规则无段落时显式说明。
- DD-3：红灯必须全部有复核动作才允许归档，前后端双重校验。
