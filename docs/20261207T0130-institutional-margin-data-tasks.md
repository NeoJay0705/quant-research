# 三大法人與融資融券資料 tasks

- 狀態：**已確認**（第 2 版，2026-12-07 使用者回覆「同意」）。
- 依據：[需求](20261207T0043-institutional-margin-data-requirements.md)、[設計](20261207T0130-institutional-margin-data-design.md)。
- 實作一律由 subagent 執行，主代理逐項驗收。前一項沒有通過驗收，不開始依賴它的下一項。
- T1、T2 的共通驗收：`uv run --locked ruff check .`、`uv run --locked ruff format --check .`、`uv run --locked mypy`、`uv run --locked pytest` 全部通過，而且沒有修改既有測試。

| # | 內容 | 執行者 | 驗收證據 | commit |
|---|---|---|---|---|
| T1 | 解析層：`official.py` 加入 4 個端點、契約與轉交（設計 §2.1、§3）；新增 `official_flows.py`（§5）；建立 `tests/fixtures/flows/`；完成設計 §8 中 IMD-01、IMD-03、IMD-06～IMD-09 的測試 | subagent | 測試結果。主代理用暫存的 8 份真實原始回應（4 個資料集 × 2018-01-02、2026-12-04），透過 `official.parse` 實際執行，核對列數與恆等式 | 是 |
| T2 | 執行層：flows lane（§2.1、§4）、`market_sessions`、`flows_read.py`（§6）、CLI（§7）、資料庫隔離；完成設計 §8 其餘測試與回歸 | subagent | 測試結果，含一個 CLI 端到端 pytest。主代理實際執行 `quant-data flows-status`，並執行一個應被拒絕的 `flows-backfill`（結束日 ≥ 今天），兩者都不連網 | 是 |
| T2' | 與 T2 同時進行：主代理起草使用說明的指令章節 | 主代理 | 草稿 | 否 |
| T3 | 依使用說明草稿，在暫存根目錄做小範圍回補（設計 §9.1）：CSV 抽查、記錄回應標題 | subagent | 執行輸出、`flows-status`、抽查對照表、回應標題。主代理重算其中 1 檔 1 天 | 否 |
| T4 | 與 T3 同時進行：review-agent-neon 唯讀審查實作與需求、設計是否一致；需要修正時由 subagent 修正 | subagent | 審查報告。主代理評估後，修正結果要通過共通驗收 | 修正時是 |
| T5 | T3、T4 都通過後，全量回補到正式根目錄，在背景執行並監看；同時完成使用說明（公布時間、限制）與私有執行手冊第 ⑤ 項 | 主代理 | 啟動後先確認最新 1 個日期的 4 個資料集都已完成；完成後提供設計 §9.2 的數字與使用說明 | 使用說明是 |

- **依賴順序**：T1 → T2（同一工作樹，依序做）→ T3 ∥ T4 → T5。
- **預估時間**：T1、T2 各約 1～2 小時；T3 約 10 分鐘；T5 約 10～12 小時。
