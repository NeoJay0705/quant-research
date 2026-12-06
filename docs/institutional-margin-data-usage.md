# 三大法人與融資融券資料：使用說明

需求與設計：
- [需求](20261207T0043-institutional-margin-data-requirements.md)
- [設計](20261207T0130-institutional-margin-data-design.md)

本文的路徑相對於 git root。

## 1. 資料內容

| dataset（讀取） | 市場 | 官方來源 | 單位 |
|---|---|---|---|
| `institutional` | twse | 證交所 T86 三大法人買賣超日報（`selectType=ALLBUT0999`） | 股 |
| `institutional` | tpex | 櫃買中心三大法人買賣明細（`sect=EW`） | 股 |
| `margin` | twse | 證交所 MI_MARGN 融資融券彙總（`selectType=ALL`） | 交易單位 |
| `margin` | tpex | 櫃買中心融資融券餘額 | 張 |

- 起日固定為 2018-01-02，日曆取自研究快取觀察到的交易日（`sessions`）。
- 每個交易日、每個資料集各發一個請求，同一來源的請求至少間隔 4 秒。
- 欄位對照見設計 §5.2；來源沒有提供的欄位一律是 null。
- 上櫃三大法人在 2018-01-12 以前是舊格式：沒有外資自營商的拆分，`foreign_total_*` 帶有旗標 `legacy_foreign_scope_unverified`。

## 2. 指令

所有指令都必須指定 `--flows-root`（本機慣例為 `artifacts/institutional-margin`），而且不能指向行情資料庫：
- flows 資料庫會標記 `store_role=flows`；
- 行情指令會拒絕 flows 資料庫，flows 指令也會拒絕沒有這個標記的既有資料庫。

```sh
# 回補或補到最新（唯一會建立 flows 資料庫的指令）：
# end 必須早於今天（台北時間），且不超過研究快取（<快取檔>，見 research-data-cache-usage.md）的 built_through
uv run --locked quant-data flows-backfill --flows-root artifacts/institutional-margin \
  --calendar-cache <快取檔> --end YYYY-MM-DD

# 續跑：處理「待補」與「失敗」（flows-backfill 只接續待補，不重試失敗）
uv run --locked quant-data flows-resume --flows-root artifacts/institutional-margin

# 狀態（不連網）
uv run --locked quant-data flows-status --flows-root artifacts/institutional-margin

# 重查「待查」（官方回應為空的日期）；只能手動執行
uv run --locked quant-data flows-recheck-empty --flows-root artifacts/institutional-margin --end YYYY-MM-DD

# 解除 403 或驗證頁造成的封鎖：先確認可以正常存取官方網站再執行；無法解除 429 冷卻
uv run --locked quant-data flows-unblock --flows-root artifacts/institutional-margin --source twse
```

- **結束碼**：
  - 0：成功；
  - 1：執行狀態為失敗、封鎖、部分完成或中斷，或其他錯誤；
  - 2：參數錯誤、資料庫角色不符，或資料庫不存在；
  - 75：已有另一個 runner 在執行。
- **執行限制**：同一時間只能執行一個 flows runner；不要和其他會存取證交所、櫃買中心的收集程式同時執行。
- **資料保存**：資料庫在 Git 忽略的目錄，沒有備份；遺失時要重新回補。目錄內的 `*.lock`、`-wal`、`-shm` 是正常的執行檔案。

- 全量回補約 8,700 個請求。兩個來源各自節流、並行執行，實測約每 2.4 秒完成 1 個請求，總共約 6 小時。建議用 `nohup … &` 在背景執行，並用 `flows-status` 監看。
- 可以先加 `--max-tasks N` 試跑。
- 回補可隨時以 Ctrl-C 中斷，下次執行 `flows-resume` 或再次執行 `flows-backfill` 即可接續。

### 停止條件（不會自動跳過）

| 狀況 | 行為 | 處理 |
|---|---|---|
| 格式不符：表頭、日期、三大法人恆等式 | 該 task 標為「失敗」，整次執行中止 | 檢查原始回應。若官方改了格式，需修改解析器後再續跑 |
| 403 或驗證頁 | 該來源持久封鎖 | 人工確認後執行 `flows-unblock` |
| 429 | 冷卻至少 1 小時，若 `Retry-After` 較長則依其時間 | 等冷卻結束後續跑 |

## 3. 研究讀取

```python
from quant_research.taiwan.flows_read import read_flows, read_flow_warnings

rows = read_flows(
    "artifacts/institutional-margin",
    "institutional",
    "twse",
    "2018-01-02",
    "2018-12-31",
    upper_bound="YYYY-MM-DD",
    symbols=["2330"],
)
```

- `upper_bound` 必填，`end` 超過它就報錯。
- 範圍內只要有一天不是「完成」，就丟出 `IncompleteFlowRangeError` 並列出日期。「完成」以外的狀態包括待補、失敗、待查，以及尚未規劃。讀取絕不會把未下載當成沒有資料。
- 只回傳個股列；彙總列與核對警示要另外用 `read_flow_warnings` 讀取。
- 全市場、多年份的資料量很大，建議用 `symbols` 或較短的期間分批讀取。

## 4. 狀態定義

| 狀態 | 意義 |
|---|---|
| 完成 | 已取得並通過格式檢查 |
| 待查 | 官方回應為空，需要人工確認後執行 `flows-recheck-empty` |
| 失敗 | 格式不符或請求失敗 |
| 待補 | 已規劃但尚未執行 |

## 5. 已知限制

- **缺列的意義**：某檔股票當天沒有出現在資料中時，不會補 0。
  - 上市 T86 推定為當日沒有法人交易：查證樣本中沒有任何一列全為 0。
  - 融資融券推定為非信用交易標的或當日沒有交易，**未查證**。
  - 上櫃三大法人**未查證**。
- **選擇參數的範圍**：回應標題只能證明請求的範圍有被接受，無法證明實際包含哪些證券。
  - T86 會回傳 `selectType=ALLBUT0999`；
  - MI_MARGN 的標題為「融資融券彙總 (全部)」；
  - 上櫃三大法人的副標題為「三大法人日交易資訊(含普通股、鉅額、零股、綜合帳戶之投信買賣成交量)」。
  - `ALLBUT0999` 不含權證，仍屬**推定**。
- **修訂**：已完成的日期不會重抓，官方事後修訂的資料偵測不到。
- **日期**：資料的日期是交易日，不是可以取得資料的時間（見第 6 節）。
- **日曆**：日曆取自研究快取中觀察到的行情日期，不是官方日曆。
- **彙總核對**：個股合計與官方彙總不一致時只記警示，不改資料。例如 2018-01-02 上市融資的前日餘額與今日餘額，個股合計都比彙總多 111，原因未知。
- **融資融券帳戶恆等式**（前日 ± 當日 − 償還 = 今日）不檢查，所有欄位都有保存，需要時可以自行計算。
- **上櫃新格式的欄位位置**：外資第 1 組與第 2 組、自營商第 5 組與第 6 組若互換，恆等式偵測不到，改以官方 CSV 抽查確認（見第 7 節）。2018-01-16 的外資自營商全部為 0，所以第 1、2 組是用 2026-12-04 的 583 列確認。

## 6. 公布時間

（待 2026-12-07 交易日查證後填寫。）在查證完成之前，研究使用時應假設資料要到收盤後的晚間才能取得。

## 7. 驗收紀錄

- **小範圍回補（2026-12-07）**：區間 2018-01-02～2018-01-16，共 11 個交易日 × 4 個資料集 = 44 個請求，耗時 1 分 47 秒。
  - 結果：全部完成，0 失敗、0 待查。
  - 上櫃三大法人格式：2018-01-12 以前為舊格式，2018-01-15 起為新格式。
- **官方 CSV 獨立比對**：
  - 2018-01-11、2018-01-16 兩天，4 個資料集 × 3 檔，共 492 個欄位，全部一致；
  - 擴大到 8 張表的全部列與欄位（約 10.8 萬欄），也沒有差異。
  - 另以 2026-12-04 上櫃三大法人的 889 列 × 24 欄比對 CSV，同樣全部一致。
- **彙總警示**：2018-01-02～2018-01-16 共 27 筆，全部是上市融資欄位，差額 1～111 交易單位。
- **全量回補**：（完成後填寫）
