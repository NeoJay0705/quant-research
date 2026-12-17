# 資料根目錄搬回專案（data-root-relocation）設計

狀態：使用者已確認；T1～T3 完成（2026-12-17）。需求：`docs/20261217T2226-data-root-relocation-requirements.md`。路徑除 `~/...` 外皆相對於 git root。

## D1 預設資料根目錄（R5）

- 套件以 editable 方式安裝（`.venv` 內為 `_editable_impl_quant_research.pth`），`src/quant_research/taiwan/storage.py` 的實際位置就在 repo 內。
- 新增 `default_root() -> Path`：
  - 由 `Path(__file__).resolve().parents[3]` 取得 repo root；當該目錄同時有 `pyproject.toml` 與 `src/quant_research/` 時，回傳 `<repo>/artifacts/taiwan-official`。
  - 其他情況（例如從 `dist/` 的 wheel 安裝到別的環境）raise `ValueError`，訊息要求明確指定 `--root`。不回退到目前工作目錄，也不回退到舊的 `~/.local/share`。
- 移除 `DEFAULT_ROOT` 常數。`SQLiteStore`、`TaiwanData`、`TaiwanWorkflow`、`OfficialWorkflow`、`schedule.render_units` 的 `root` 參數預設改為 `None`；值為 `None` 時呼叫 `default_root()`。
- CLI：`--root` 預設改為 `None`。現有 `except ValueError` 已會輸出 JSON 錯誤並 exit 2，不需新增處理。
- 不採用「相對目前工作目錄」（`mr_collect.py` 的寫法）：在別的目錄執行寫入命令時，會在那裡建立新的空 DB，違反 R5。

## D2 研究結果保護（R6）

- `src/quant_research/research/results.py`：受保護清單改用 `default_root()`；若 `default_root()` raise `ValueError`（非 repo 安裝），就略過這一項，只保留呼叫端提供的 `protected_input_dirs`。

## D3 搬移步驟（R1、R2、R9）

1. 確認沒有任何程式使用 `~/.local/share/quant-research/`，且三個目的地都不存在。
2. 記錄 `state.sqlite3` 的 inode 與大小。
3. 三個目錄各用一次 `mv`（同一檔案系統，即為 rename）。
4. `rmdir ~/.local/share/quant-research`（只有空目錄才會成功）。
5. 比對 inode 與大小是否和搬移前相同。

## D4 引用更新（R7、R8）

- 程式與測試：`storage.py`、`workflow.py`、`official_workflow.py`、`schedule.py`、`cli.py`、`results.py`、`tests/test_research_results.py`，以及新增 `default_root()` 的測試。
- 文件（現況）：`README.md`、`AGENT.md`、`docs/project-design.md`、`docs/dataset-local-validation-usage.md`、`docs/robot-first-strategy-research-usage.md`。
- 被 git 忽略、不 commit：四個研究目錄（`model-research/<研究>/config.json`）的 `etf_db`，改成 `artifacts/taiwan-official/state.sqlite3`（與同檔其他欄位一樣使用相對 repo root 的寫法）；`model-research/data-catchup/data-catchup-runbook.md`。
- 實作前查證的修正（2026-12-17 22:38）：
  - 其中兩個研究（另有一個研究共用其中一份 config）用 `Path(cfg["etf_db"])` 開檔，相對路徑會依工作目錄解析，所以 `etf_db` 改寫新位置的絕對路徑。這些 config 被 git 忽略，不會進 repo。
  - 四個研究的 `ledger.md` 實驗卡記錄了 config sha256（和目前檔案相同）。改 `etf_db` 會讓之後重跑時的 config 雜湊和實驗卡不同。待使用者決定處理方式。
- 不改（R8）：其餘已完成的 requirements/design 文件、`results/**/run.json`、`artifacts/` 內既有紀錄。

## 驗證（每項都對應一條需求，缺一項就無法證明該需求）

| # | 驗證 | 需求 | 為何不能刪 |
|---|---|---|---|
| V1 | 在 repo root 與 `/tmp` 各執行一次 `default_root()`，都得到 `<repo>/artifacts/taiwan-official` | R5 | 證明結果不受工作目錄影響 |
| V2 | 測試：模擬非 repo 安裝時 `default_root()` raise，且不建立任何目錄 | R5 | 證明不會在別處建空 DB |
| V3 | 測試：`save_run` 寫入 `default_root()` 底下時被拒絕 | R6 | 保護從舊路徑改到新路徑 |
| V4 | 搬移前後 `state.sqlite3` 的 inode 與大小相同；舊目錄不存在 | R1、R2、R9 | 證明是原檔搬移且完整 |
| V5 | 搬移後在 `/tmp` 執行 `uv run --project <repo> quant-data status`（不帶 `--root`），輸出和搬移前在舊路徑執行的結果相同 | R1、R5 | 實際執行的 CLI 讀到同一份資料 |
| V6 | 4 個 config 的 `etf_db` 指向的檔案存在，且 inode 與 V4 相同；R7 清單內的檔案已沒有舊路徑 | R7 | 現役研究不會讀不到 DB |
| V7 | 全套 pytest、ruff、mypy 通過 | 回歸 | 確認改簽名沒有破壞其他呼叫端 |

## 實作後補充（T3 review）

- `docs/taiwan-equity-data-design.md` 自述「說明現存實作」，且 `docs/project-design.md` 指向它查預設值，因此歸為現況文件（R3），已更新預設 root 與範例；不屬 R8 的歷史文件。
- 另一個進行中的研究，其資料庫路徑設定已以新路徑為第一順位，本次不改。
