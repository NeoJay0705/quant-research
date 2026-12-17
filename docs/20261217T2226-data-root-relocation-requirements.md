# 資料根目錄搬回專案（data-root-relocation）需求

狀態：使用者於 2026-12-17 確認 R1～R9（第 3 輪「同意」）。路徑除 `~/...` 外皆相對於 git root。

## 背景（已查證，2026-12-17）

- 專案在 repo 外產生的資料只有 `~/.local/share/quant-research/`，約 40G：
  - `taiwan/`（29G）：`quant-data` 預設資料根目錄，含 `state.sqlite3`（官方行情、公司事件）與 `raw/`。
  - `download-runs/`（11G）：2018～2026-10-22 正式下載批次的紀錄、腳本、DB 備份。
  - `source-validation/`（684M）：2026-10-22～24 資料來源驗證的外部資料與紀錄。
- 其他下載資料（集保 `artifacts/tdcc-shareholding/`、法人融資 `artifacts/institutional-margin/`、月營收 `artifacts/monthly-revenue/`、衍生品 `artifacts/derivatives-data/`）都在 `artifacts/`；`artifacts/` 已在 `.gitignore`。
- 與 `artifacts/` 同一檔案系統，搬移為 rename，不需額外空間。
- DB 內 `raw_path` 存相對於資料根目錄的路徑（`src/quant_research/taiwan/storage.py`），搬移後 DB 不需改寫。
- 其他 agent 工具在 home 下的 session/cache（`.claude`、`.gemini`、`.copilot`）不是專案資料，不在範圍。

## 已確認需求

- R1 目的地：搬到 `artifacts/`，與集保等其他下載資料放一起。
- R2 範圍：`~/.local/share/quant-research/` 下全部三個子目錄。
- R3 做法：實際搬移，並更新程式預設值、現役設定與現況文件；舊位置不留 symlink。

## 衍生需求（已確認）

- R4 目的地名稱（建議）：
  - `~/.local/share/quant-research/taiwan/` → `artifacts/taiwan-official/`
  - `~/.local/share/quant-research/download-runs/` → `artifacts/taiwan-official-download-runs/`
  - `~/.local/share/quant-research/source-validation/` → `artifacts/source-validation/`
- R5 預設資料根目錄：在 repo 內以 `uv run quant-data ...` 執行且未給 `--root` 時，使用 `artifacts/taiwan-official/`；不論目前工作目錄為何，都不得因路徑解析錯誤而在別處建立新的空 DB。
- R6 研究結果保護：`save_run` 原本拒絕寫入舊資料根目錄，改為拒絕寫入新資料根目錄。
- R7 要更新的現況引用：`src/quant_research/taiwan/storage.py`、`src/quant_research/research/results.py`、`tests/test_research_results.py`、`README.md`、`AGENT.md`、`docs/project-design.md`、各 `*-usage.md`、`model-research/*/config.json` 的 `etf_db`、`model-research/data-catchup/data-catchup-runbook.md`。
- R8 不改的歷史紀錄：已完成的 requirements/design 文件、`model-research/*/results/**/run.json`、`artifacts/` 既有紀錄、搬移目錄內部的舊紀錄與腳本；它們記錄當時實際使用的路徑。
- R9 搬移完成後刪除已清空的 `~/.local/share/quant-research/`。

## 驗收（草案）

- 舊位置不存在；新位置的 `state.sqlite3` 大小與搬移前相同，`quant-data status`（不帶 `--root`）讀到既有資料。
- 現役 config 使用新路徑，任一研究以新路徑讀 `etf_db` 成功。
- `save_run` 寫入新資料根目錄內時被拒絕（測試）。
