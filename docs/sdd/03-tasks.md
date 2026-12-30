# 任务基线｜项目建议书预审智能体 V1.0

- [x] T1 规则包与 8 份合成样例（验证：`python3 -m app samples`）。
- [x] T2 解析 + 12 条规则 + 证据定位（验证：单元测试 + `python3 -m app review`）。
- [x] T3 黄金集评测（验证：`python3 -m app eval` 8/8）。
- [x] T4 SQLite 存储、复核动作、归档闸门、证据包导出（验证：`python3 -m unittest`）。
- [x] T5 本地 HTTP 服务与单页界面（验证：浏览器实测 + API 冒烟）。
- [ ] T6 截图与最终 README 数字回填（验证：README 数字与 `python3 -m app eval` 一致）。
