# 三大法人與融資融券資料設計（institutional-margin-data）

- 狀態：**已確認**（設計第 2 版，2026-12-07 使用者回覆「同意」）；已依唯讀審查修訂（見 §11）。
- 需求：[三大法人與融資融券資料需求](20261207T0043-institutional-margin-data-requirements.md)（已確認，IMD-01～IMD-13）。
- 原則：只做需求必要的部分；沿用既有官方下載框架的節流、封鎖、原始資料保存與續跑語意，不另造一套。

## 1. 設計前查證結果（2026-12-07，線上約 16 個請求，間隔 4 秒以上；其餘以暫存的原始回應離線檢查）

| 項目 | 結果 | 證據 |
|---|---|---|
| 上櫃三大法人格式變更 | 最後一個舊格式日 2018-01-12，第一個新格式日 2018-01-15。舊格式只涵蓋 2018-01-02～2018-01-12，共 9 個交易日 | 用研究快取 `tpex` sessions 二分搜尋 11 次 |
| 上櫃新格式群組順序 | 依官方 CSV 表頭（`response=csv`）：外資及陸資(不含外資自營商)、外資自營商、外資及陸資、投信、自營商(自行買賣)、自營商(避險)、自營商，各有買進、賣出、買賣超，最後是三大法人買賣超股數合計 | 2026-12-04 的 889 列都滿足：各組 買 − 賣 = 超；第 3 組 = 第 1 組 + 第 2 組；第 7 組 = 第 5 組 + 第 6 組；合計 = 第 3、4、7 組相加 |
| 上櫃舊格式 | 欄位為外資及陸資、投信、自營淨買、自營商(自行)、自營商(避險)、三大法人。475 列都滿足：各組 買 − 賣 = 超；自營淨買 = 自行 + 避險；三大法人 = 外資 + 投信 + 自營 | 2018-01-02 |
| 上市 T86 | 表頭在 2018-01-02 與 2026-12-04 完全相同。兩天的 903 列與 1,343 列都滿足：各組 買 − 賣 = 超；自營商合計 = 自行 + 避險；三大法人 = 外陸資(不含) + 外資自營商 + 投信 + 自營商合計。**沒有任何一列全為 0**。最上層 `total` 等於列數，回應裡沒有合計列；`hints` 為「單位：股」 | 兩個日期 |
| MI_MARGN | 兩天的統計表與個股表，表頭完全相同；個股表另有 `groups`（股票 2、融資 6、融券 6、空 1、空 1）；統計表的列標固定為「融資(交易單位)」「融券(交易單位)」「融資金額(仟元)」。個股的融資買進、賣出與融券各欄加總，等於統計表的「(交易單位)」列 | 兩個日期 |
| 上櫃融資融券 | 表格 `summary` 有「合計(張)」與「融資金(仟元)」兩列。「合計(張)」的 10 個數量欄，等於個股加總（2 天全部相等） | 兩個日期 |
| 上櫃三大法人 | 回應中有一個空的 `{}` 表格，`summary` 為空，沒有合計列 | 兩個日期 |
| 融資融券帳戶恆等式 | 融資：前日 + 買 − 賣 − 償 = 今日；融券：前日 + 賣 − 買 − 償 = 今日。上市、上櫃各 2 天都全部成立 | 兩個日期 |
| MI_MARGN 統計核對 | 2018-01-02 的融資今日餘額：個股合計 9,550,162，統計表 9,550,051，差 111；統計表自身的恆等式成立。原因未知，依 IMD-09 記為警示 | 2018-01-02 |
| 公布時間 | 2026-12-07 交易日輪詢中（一次性，非常駐），結果寫入使用說明 | IMD-13 |

## 2. 架構決定

在既有 `OfficialWorkflow` 加一條 **`flows` lane**，不另寫新的執行器。

- **理由**：IMD-04～IMD-06 要求的語意，既有 lane 都已實作並有測試，包括：
  - 單一 runner 鎖；
  - 每來源節流；
  - 403 或驗證頁時持久封鎖；
  - 429 冷卻至少 1 小時，並遵守 `Retry-After`；
  - 有限次重試；
  - 原始資料 append-only，以及 task、snapshot、edition；
  - SIGINT 中斷與恢復。
- **代價**：要修改核心程式。既有 quotes 與 events 的行為、以及既有測試，都**不得改變**，以「既有測試全數通過且未被修改」作為回歸證據。
- **資料隔離**：使用獨立的資料根目錄（本機為 `artifacts/institutional-margin/`）。第一次初始化時寫入 `settings.store_role='flows'`：
  - flows 指令拒絕使用沒有這個標記、但已存在的資料庫；
  - 既有指令拒絕使用帶有這個標記的資料庫。

### 2.1 變更範圍與既有寫死 quotes 的位置

| 模組 | 變更 |
|---|---|
| `taiwan/official.py` | `URLS` 加 4 個端點；`_params` 加 4 個 `{"date"}` 契約與固定參數（§3）；`parse` 對這 4 個資料集轉交 `official_flows.parse_flow`。**轉交的位置**：在既有 403、429、captcha 檢查之後，在既有 stat 白名單檢查（`official.py` 約第 228～235 行）之前，因為該白名單只接受 MI_INDEX 的空回應字樣。 |
| `taiwan/official_flows.py`（新） | 表頭契約、欄位對應、數字解析、恆等式、彙總核對。純函式，只 import `sources`，避免與 `official.py` 的 `OfficialBatch` 循環引用；回傳值由 `official.parse` 包成 `OfficialBatch`。 |
| `taiwan/official_workflow.py` | 新增 `flows_backfill`、`flows_resume`、`flows_recheck_empty`、`flows_unblock`、`flows_status` 與 `_plan_flows`、`_recover_flows`。下列寫死 quotes 的位置要改成依 lane 分支，quotes 與 events 的路徑維持原樣：<br>- `_execute` 的 run kind（約第 827 行）：flows 用 `official-flows:*`；<br>- `_fetch` 的 snapshot `scope_key`（約第 1150 行），以及 `_save_invalid` 的 scope（約第 1472 行）：flows 用 `official-v1:flows:...`；<br>- `_recover` 只篩選 `official-quotes:%`（約第 692 行）：flows 另用 `_recover_flows`；<br>- `resume` 的 lane 檢查（約第 422 行）：flows 用自己的入口；<br>- `_fetch` 的節流秒數（約第 1050、1102 行的常數 2）：改為依 envelope 的 lane 查表 `{"quotes": 2, "events": 2, "flows": 4}`，不新增建構參數；<br>- `_plan_dates`（會寫 `official_quotes_start`，且每個 source 只有一個 dataset）：**不改**，flows 用 `_plan_flows`。 |
| `taiwan/flows_read.py`（新） | 研究用的唯讀讀取介面（§6）。 |
| `research/cache.py` | 新增公開唯讀函式 `market_sessions(cache_path, market, start, end)`；範圍超出 `[coverage_start, built_through]` 時丟出 `CacheCoverageError`。 |
| `taiwan/cli.py` | 子命令 `flows-backfill`、`flows-resume`、`flows-recheck-empty`、`flows-status`、`flows-unblock`，必須指定 `--flows-root`；只在 flows 分支 lazy import `research.cache`。 |
| `docs/institutional-margin-data-usage.md`（新） | 使用說明（IMD-13）。 |

## 3. 端點與請求（IMD-01、IMD-03）

| dataset | market | URL | 固定參數 | 日期 |
|---|---|---|---|---|
| `T86` | twse | `https://www.twse.com.tw/rwd/zh/fund/T86` | `selectType=ALLBUT0999`、`response=json` | `date=YYYYMMDD` |
| `MI_MARGN` | twse | `https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN` | `selectType=ALL`、`response=json` | `date=YYYYMMDD` |
| `instiDailyTrade` | tpex | `https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade` | `type=Daily`、`sect=EW`、`response=json` | `date=YYYY/MM/DD` |
| `marginBalance` | tpex | `https://www.tpex.org.tw/www/zh-tw/margin/balance` | `response=json` | `date=YYYY/MM/DD` |

- 選擇參數的推定範圍：`ALLBUT0999` 為全部但不含權證；`ALL` 為全部；`sect=EW` 為上櫃全部。**以上未查證**，T3 要記錄回應標題作為證據，並寫入使用說明。
- 每個（dataset, market, date）一個 task；logical key 沿用既有規則，`lane=flows`。

## 4. 規劃、狀態與封鎖（IMD-02、IMD-04、IMD-05）

### 4.1 規劃

1. **起點固定**：起日固定為 2018-01-02，沒有 `--start`。每次規劃都涵蓋 `[2018-01-02, end]` 內所有 session，已完成的不重建，因此已規劃的範圍沒有空洞。
   - 每個市場在 `settings` 記錄 `flows_planned_through:<market>`，只增不減。
2. **讀取 sessions**：用 `market_sessions(--calendar-cache, …)`，範圍超出快取涵蓋時報錯。
3. **結束日限制**：`flows_backfill` 用可注入的 `now()` 檢查，`end` 必須早於台北時間的今天。
4. **日曆缺口**：範圍內的平日不在 sessions 的，按市場列在結果的 `calendar_gaps`。
5. **順序**：日期由新到舊；同一天依 source、dataset。

### 4.2 狀態

| 需求狀態 | 實作 |
|---|---|
| 完成 | 最新 edition 為 `completed`，且 snapshot 的 `validation_state='valid'` |
| 待查 | 最新 edition 為 `completed`，且 snapshot 的 `validation_state='empty_unverified'` |
| 失敗 | 最新 edition 為 `failed` |
| 待補 | 最新 edition 為 `pending` |

- **續跑**：`flows-resume` 處理 `pending` 與 `failed`。任何失敗都會中止該次執行，失敗只會在明確執行 resume 時重試；格式不符的失敗會持續中止，直到修正解析器（fail closed）。
- **監看**：全量回補（T5）需要監看，不做「遇錯跳過繼續」。
- **待查重查**：`flows-recheck-empty --end <date>` 只對 `[2018-01-02, end]` 內的「待查」鍵建立新 edition 並執行；不會自動重查。

### 4.3 封鎖

- 沿用 `source_blocks`。
- `flows-unblock --source twse|tpex` **只處理 `state='blocked'`**：
  - 遇到尚未到期的 cooldown 時拒絕；
  - 解除時把 state 改為 `cleared`，並在 `settings` 寫入 `flows_unblocked:<source>`，內容為時間與原因。

## 5. 解析（IMD-06～IMD-09）

### 5.1 共通規則

- **空回應**（判斷順序在日期檢查之前）：
  - TWSE：`stat` 為已知的「沒有符合條件的資料」字樣 → 空，記為待查；
  - TPEx：資料表 0 列 → 空，記為待查；
  - 空回應的日期欄位只在存在時檢查。
- **非空回應**：
  - 必須有日期欄位，且等於請求的日期，缺少或不同都是 `ContractError`；
  - TWSE 看最上層 `date`（YYYYMMDD）；
  - TPEx 看最上層 `date`（YYYYMMDD）與表格 `date`（民國 YYY/MM/DD），兩者都要相等。
- **結構**：
  - TWSE 的 `stat` 必須是 `OK`；TPEx 的 `stat` 必須是 `ok`；
  - 有 `total` 或 `totalCount` 時必須等於列數；
  - 其他結構一律 `ContractError`。
- **表頭**：以完整、有順序的欄名清單比對（§5.2），MI_MARGN 另外比對 `groups` 與統計表的三個列標，不符就 `ContractError`。
- **數字**：
  - 去除千分位，接受負號；
  - `""`、`"-"`、`"--"` 轉為 null，並在該列加上旗標 `placeholder:<欄位>`；
  - 其他非整數一律 `ContractError`；
  - 百分比欄以 Decimal 字串保存。
- **代號**：去除前後空白，保留原字串。空字串或「合計」等非代號，一律 `ContractError`。

### 5.2 欄位對應

- 三大法人：`kind="flow_institutional"`，單位為股。
- 融資融券：`kind="flow_margin"`。`unit` 欄取自來源字樣：上市用統計表列標的「交易單位」，上櫃用欄名的「張」。
- 每列都保存 `source_format` 與 `name`。來源沒有的欄位一律 null，不推算。

**三大法人：**

| 欄位 | 上市 T86（19 欄） | 上櫃新（24 欄，2018-01-15 起） | 上櫃舊（16 欄，2018-01-12 以前） |
|---|---|---|---|
| `foreign_ex_dealer_buy/sell/net` | 外陸資(不含外資自營商) | 群組 1 | null |
| `foreign_dealer_buy/sell/net` | 外資自營商 | 群組 2 | null |
| `foreign_total_buy/sell/net` | null | 群組 3 | 外資及陸資，並加旗標 `legacy_foreign_scope_unverified` |
| `trust_buy/sell/net` | 投信 | 群組 4 | 投信 |
| `dealer_prop_buy/sell/net` | 自營商(自行買賣) | 群組 5 | 自營商(自行買賣) |
| `dealer_hedge_buy/sell/net` | 自營商(避險) | 群組 6 | 自營商(避險) |
| `dealer_buy/sell` | null | 群組 7 的買、賣 | null |
| `dealer_net` | 自營商買賣超股數 | 群組 7 的超 | 自營淨買股數 |
| `total_net` | 三大法人買賣超股數 | 三大法人買賣超股數合計 | 三大法人買賣超股數 |

**恆等式**（任一列不成立 → `ContractError`）：
- 每組：buy − sell = net；
- `dealer_net = dealer_prop_net + dealer_hedge_net`；
- 上市：`total_net = foreign_ex_dealer_net + foreign_dealer_net + trust_net + dealer_net`；
- 上櫃新：`foreign_total_net = foreign_ex_dealer_net + foreign_dealer_net`，且 `total_net = foreign_total_net + trust_net + dealer_net`；
- 上櫃舊：`total_net = foreign_total_net + trust_net + dealer_net`。

上櫃新格式中，若第 1 組與第 2 組、或第 5 組與第 6 組的位置互換，恆等式偵測不到，由 T3 對照 CSV 抽查保護（§9.1）。

**融資融券：**

| 欄位 | 上市 MI_MARGN 個股表（16 欄） | 上櫃（20 欄） |
|---|---|---|
| `margin_buy, margin_sell, margin_cash_repay, margin_prev, margin_balance, margin_limit` | 融資群組：買進、賣出、現金償還、前日餘額、今日餘額、次一營業日限額 | 資買、資賣、現償、前資餘額(張)、資餘額、資限額 |
| `short_cover, short_sell, short_stock_repay, short_prev, short_balance, short_limit` | 融券群組：買進、賣出、現券償還、前日餘額、今日餘額、次一營業日限額 | 券買、券賣、券償、前券餘額(張)、券餘額、券限額 |
| `offset` | 資券互抵 | 資券相抵(張) |
| `margin_finance_held, margin_use_pct, short_finance_held, short_use_pct` | null | 資屬證金、資使用率(%)、券屬證金、券使用率(%) |
| `note` | 註記 | 備註 |

**彙總與警示**（IMD-01、IMD-09）：
- MI_MARGN 的統計表 3 列，以及上櫃 `summary` 的 2 列，存成 `kind="flow_margin_summary"`（symbol 為 null），讀取介面不回傳。
- 以「交易單位」或「張」為單位的列，與個股合計逐欄核對。不一致時存一筆 `kind="flow_quality_warning"`，記錄欄位、個股合計、彙總值與差額，不改資料。
- 金額列只保存，不核對。

### 5.3 空回應與缺列（IMD-08）

- **空回應**：snapshot 標為 `empty_unverified`，不寫任何列。
- **缺列**：不補列。使用說明寫明：
  - 上市 T86 缺列，推定為當日沒有法人交易（§1 的證據）；
  - 融資融券缺列，推定為非信用交易標的或當日沒有交易，**未查證**；
  - 上櫃三大法人缺列，**未查證**。

## 6. 研究讀取介面（IMD-10）

```python
read_flows(root, dataset, market, start, end, *, upper_bound, symbols=None) -> list[dict]
read_flow_warnings(root, start, end, *, upper_bound) -> list[dict]
```

- `dataset` 只接受 `institutional` 或 `margin`，搭配 `market`（`twse`、`tpex`）。
- 以 `mode=ro` 唯讀連線，`PRAGMA query_only=ON`，在單一交易中完成。
- **參數錯誤**（`ValueError`）：`end > upper_bound`，或 `start > end`。
- **涵蓋不足**（`IncompleteFlowRangeError`，附日期清單）：
  - `start < 2018-01-02`；
  - `end > flows_planned_through:<market>`；
  - 範圍內有 task 的最新 edition 不是「完成」。
- **回傳**：只回傳個股列。payload 解碼後包含 `date`、`symbol`、`unit`、`quality_flags`。
- **使用建議**：全市場、多年份的資料量很大，建議依 `symbols` 或較短的期間呼叫，寫入使用說明。

## 7. 狀態查詢（IMD-11）

`flows-status --flows-root` 不連網，輸出 JSON：
- 每個（dataset, market）各狀態的數量；
- 最新「完成」日；
- `flows_planned_through`；
- `source_blocks`；
- 最近一次 run 的狀態與錯誤。

## 8. 測試（合成；樣本放在 `tests/fixtures/flows/`，只用真實表頭加上 2～3 列手工改寫的數字）

| 需求 | 測試 |
|---|---|
| IMD-01、IMD-07 | 5 種表頭各一個正例，個股列數正確；欄位順序錯、日期不符、非空回應缺日期、恆等式不成立 → 失敗 |
| IMD-02 | 非 session 日不規劃，`calendar_gaps` 正確；`end` 超過 `built_through`、早於 `coverage_start`、或 ≥ 今天（假時鐘）→ 拒絕 |
| IMD-03 | allowlist 外的 dataset 或多餘參數 → 拒絕 |
| IMD-04 | flows 間隔 ≥ 4 秒（假時鐘），且 quotes 仍是 2 秒；403 → 持久封鎖，`flows-unblock` 後才可續跑；`flows-unblock` 不會解除未到期的冷卻；runner 鎖互斥 |
| IMD-05 | 中斷後續跑，結果與一次跑完相同；「待查」不被 resume 重抓，只被 recheck 重抓 |
| IMD-06 | 由保存的原始回應重新解析，records 相同；placeholder → null 加旗標；未知數字格式 → 失敗 |
| IMD-08 | 空回應 → 待查，0 列 |
| IMD-09 | 彙總不符 → 產生警示，資料不變 |
| IMD-10 | 超過上限、範圍內有未完成、超出已規劃範圍 → 錯誤；正常範圍回傳正確列，且不回傳彙總列與缺列的代號 |
| IMD-11 | 狀態查詢在禁止連網的 transport 下可以執行 |
| 隔離 | flows 指令拒絕沒有 `store_role` 的既有資料庫；既有指令拒絕 flows 資料庫 |
| 回歸 | 既有測試全部通過，且未被修改 |

## 9. 實際執行驗收（真實資料）

1. **小範圍回補（T3，寫入暫存根目錄）**：
   - 結束日 2018-01-16，依固定起日規劃 2018-01-02～2018-01-16（約 11 個 session × 4 個資料集 ≈ 44 個請求），不需要特殊參數。
   - 涵蓋上櫃格式變更前後的日期，四個資料集都要成功。
   - 近期格式不在 T3 驗證：T5 由新到舊執行，第一批請求就是近期日期，格式不符會立即停止。
   - 用官方 CSV（`response=csv`，與網頁同源的下載格式）抽查 3 檔、2 天，其中要有 1 個上櫃新格式日，而且挑第 1 組 ≠ 第 2 組、第 5 組 ≠ 第 6 組的列。
   - 記錄 `ALLBUT0999`、`ALL`、`EW` 的回應標題。
2. **全量回補（T5，正式根目錄 `artifacts/institutional-margin/`）**：2018-01-02 至研究快取的 `built_through`，以 `nohup` 在背景執行，可中斷續跑。完成後要有：
   - 各（dataset, market）的「完成」數等於 session 數，不相等時列出；
   - `calendar_gaps`；
   - 警示報告，包含筆數與差額大小。
3. **公布時間**：查證結果寫入使用說明；結束日規則維持「早於今天」。

## 10. 非功能性判斷

- **併發**：單機、單程序、依序發出請求，不需要併發設計。
- **資料量**：約 8,700 個請求，原始回應約 1～2 GB，records 約 900 萬列。
- **讀取效能**：沿用既有 `records_lookup`（kind, symbol, record_date）索引，不另建型別化資料表。
- **外部服務的例外處理**：沿用既有方式。新增的只有格式契約與恆等式，不符合就停止（fail closed）。

## 11. 審查紀錄（2026-12-07，review-agent-fable 唯讀審查）

結論為「修正後接受」，沒有 blocker；major 7 項、minor 17 項，主代理逐項評估如下。

- **採納後修改**：
  - F1：起日固定、規劃不留空洞、T3 改用暫存根目錄（§4.1、§9.1）。
  - F2、F3、F14：主代理用暫存的原始回應離線查證，結果寫入 §1；MI_MARGN 表頭兩天相同；上櫃融資融券有「合計」列，已納入處理。
  - F4（§4.3）、F5（§2.1）、F7（§2.1）、F8（§5.1）、F9（§4.2）、F10（§2.1）、F11（§4.1）、F12（§2）、F13（§5.2）、F15（§5.2、§9.1）。
  - F16：用官方 CSV 抽查。它是同一網頁的官方下載格式，比畫面數字更能核對欄位位置；與需求原文「官方網頁顯示的數值」的差異，已告知使用者。
  - F17、F18、F19：見 tasks。
  - F20（§9.1）、F21（§5.3）、F22（§9.2）、F23（§6）、F24（刪除磁碟空間的敘述）。
- **刪減**：
  - `margin_identity_mismatch` 旗標；
  - 舊有的 `min_interval` 建構參數；
  - 放寬結束日規則的決策；
  - 「研究讀取上限」一行（移到私有執行手冊）；
  - 獨立的重複代號測試與缺列測試（併入其他測試）。
- **不採納**：審查建議 `flows-status` 刪除「最近一次 run」欄位。主代理保留：它幾乎沒有成本，而且全量回補需要靠它監看。
