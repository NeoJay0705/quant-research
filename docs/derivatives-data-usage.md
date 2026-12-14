# 期貨、權證與盤中零股資料：使用說明

本文的路徑相對於 git root。

## 1. 資料來源

下載只會請求下列官方網址（程式內有白名單，其他網址、參數一律拒絕）。

| 資料集 | 資料表 | 來源 | 網址 | 請求單位 |
|---|---|---|---|---|
| D1 | `fut_daily` | 期交所 期貨每日交易行情下載 | `https://www.taifex.com.tw/cht/3/futDataDown` | 完整年度用年度 zip；其餘每次一個月以內的日期範圍 |
| D2 | `large_trader` | 期交所 大額交易人未沖銷部位下載 | `https://www.taifex.com.tw/cht/3/largeTraderFutDown` | 每次一季以內的日期範圍 |
| D3 | `contract_adjust` | 期交所 契約調整公告 | `https://www.taifex.com.tw/cht/11/adjustContract` | 年度（結束日所在年與前一年）；每次 `deriv-backfill` 都會重新請求 |
| D4 | `warrant_daily`（上市） | 證交所 每日收盤行情 | `https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX`（`type=ALL`） | 每交易日 1 次 |
| D5 | `warrant_daily`（上櫃） | 櫃買中心 上櫃股票行情 | `https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes`（`id=EW`） | 每交易日 1 次；先用本機官方行情庫的原始檔，缺檔才連網 |
| D6 | `warrant_terms` | 公開資訊觀測站 權證資料查詢 | `https://mopsov.twse.com.tw/mops/web/ajax_t90sb01` | 上市、上櫃各自依到期年月查已到期，加上目前在市；逐頁取得。目前在市（兩個市場、所有頁）與結束月、結束月前一個月的已到期查詢，每次 `deriv-backfill` 都會重新請求 |
| D7 | `oddlot_daily`（上市） | 證交所 盤中零股交易行情 | `https://www.twse.com.tw/rwd/zh/afterTrading/TWTC7U` | 每交易日 1 次 |
| D8 | `oddlot_daily`（上櫃） | 櫃買中心 盤中零股交易行情 | `https://www.tpex.org.tw/www/zh-tw/afterTrading/oddQuote` | 每交易日 1 次 |

- 起日不早於 2018-01-01；`--end` 必須早於今天（台北時間）。
- 交易日取自交易日曆快取（`<快取檔>`，見 `research-data-cache-usage.md`）的 `sessions`，非交易日不請求。
- 衍生資料（`security_names`、`contract_map`、`adjust_events`）不連網，由已存資料與官方行情庫推得（見第 3 節）。

## 2. 資料根目錄

```text
<資料根目錄>/
  .deriv-root            角色標記檔（寫入類指令只接受有這個檔案的目錄）
  derivatives.sqlite3    資料表（WAL）
  audit.sqlite3          runs、requests（每個請求單位的狀態與時間）、source_blocks
  raw/<來源>/<UTC 日期>/<sha256>.bin.gz   原始回應（gzip 壓縮；sha256 為解壓後內容的雜湊）
  logs/
  deriv.lock             寫入類指令的單一程序鎖
```

- 本機慣例為 `artifacts/derivatives-data`（Git 忽略）。
- 資料根目錄與官方行情庫分開：寫入類指令會拒絕含 `state.sqlite3` 的目錄，也拒絕沒有 `.deriv-root` 的目錄；首次建立要加 `--init`。
- 官方行情庫（`--quotes-root`）只以唯讀方式開啟，不會寫入；連網補的檔案只存在資料根目錄。
- 所有資料表都有 `source_snapshot`（原始檔 sha256；衍生表為固定的衍生規則標記）與 `fetched_at`。數字從原始字串解析，`--` 與空字串為 NULL。

## 3. 指令

```sh
# 建立資料根目錄並下載（--datasets 可指定 D1..D8 的子集，預設全部）
uv run --locked quant-data deriv-backfill --deriv-root <資料根目錄> \
  --calendar-cache <快取檔> --quotes-root <行情庫目錄> \
  --start YYYY-MM-DD --end YYYY-MM-DD --init

# 之後的回補不需要 --init；--max-requests N 可以先少量試跑
uv run --locked quant-data deriv-backfill --deriv-root <資料根目錄> \
  --calendar-cache <快取檔> --quotes-root <行情庫目錄> \
  --start YYYY-MM-DD --end YYYY-MM-DD

# 續跑：處理「待處理」與「失敗」的請求單位
uv run --locked quant-data deriv-resume --deriv-root <資料根目錄> --quotes-root <行情庫目錄>

# 狀態（不連網、不寫入）：各資料集的最新完成日、各狀態數量、失敗清單、來源封鎖
uv run --locked quant-data deriv-status --deriv-root <資料根目錄>

# 由已存資料產生對照表（不連網；只寫入資料根目錄，行情庫唯讀）
uv run --locked quant-data deriv-derive --deriv-root <資料根目錄> --quotes-root <行情庫目錄>

# 覆蓋率報告（唯讀）；指定日期起只輸出列數與缺漏日
uv run --locked quant-data deriv-report --deriv-root <資料根目錄> \
  --calendar-cache <快取檔> --counts-only-from YYYY-MM-DD --out <報告檔.json>
```

- **結束碼**：0 成功；1 執行狀態為失敗、封鎖、部分完成或中斷，或其他錯誤；2 參數錯誤或資料根目錄不符；75 已有另一個寫入類指令在執行。
- **可中斷**：Ctrl-C 之後執行 `deriv-resume` 或重跑同一個 `deriv-backfill` 即可接續；已完成的單位不會重抓（見下方「重新請求」）。
- **重新請求**：下列會隨時間增加內容的單位，每次 `deriv-backfill` 都會重新排入（新一次嘗試；舊的原始檔保留；寫入為 upsert，可重複）：D6 目前在市頁面（上市、上櫃的所有頁；頁數增加時一併請求新的頁面）、D6 已到期查詢中結束月與其前一個月、D3 的結束年與前一年。其他單位維持已完成就略過。`deriv-resume` 不會強制重新請求，只處理尚未完成或失敗的單位。
- **D6 分頁規則**：公開資訊觀測站每頁 1000 列，頁面上的總頁數是四捨五入而非無條件進位（例如 48,407 列顯示 `1/48`），最後一個不滿頁的頁面可能不在總頁數內。因此：第 1 頁之後排入第 2 頁到總頁數；此外，只要某頁（第 1 頁或後續頁）是該查詢目前排入的最後一頁且剛好 1000 列，就再排入下一頁（`pageno` 上限 `MAX_PAGES` = 500），直到某頁少於 1000 列，或回應為無資料（`查無所需資料`，且無頁碼）為止。無資料的頁面記為 `empty`，是正常的終點；頁碼大於總頁數（如 `16/15`）只有在它正好是前一頁的下一頁時才接受，其他頁碼不符一律為 `failed`。已到期查詢的頁碼 `1/0`（含結果表）視為單頁。
- **補齊舊資料**：依舊規則下載、已是 `done` 的 D6 查詢，若最後一個已取得的頁面剛好 1000 列且沒有下一頁的單位，`deriv-resume` 會重新解析該頁已存的原始檔計算列數，把下一頁加入為 `pending` 並請求（之後依同一規則繼續）；`deriv-backfill` 對其範圍內的查詢做同樣處理。補齊後再執行 `deriv-resume` 不會再有新請求。原始檔遺失或無法解析的查詢會列入執行結果的 `errors`，該查詢不變。
- **背景執行**：全量回補需要數小時，建議用 `(setsid nohup <指令> > <記錄檔> 2>&1 < /dev/null &)` 執行，再用 `deriv-status` 監看。
- **節奏**：同一個來源的請求，開始時間至少間隔 4 秒（公開資訊觀測站 6 秒）；四個來源各自節流、並行。
- **不要同時執行其他下載程式**：同一時間只能有一個寫入類指令；也不要和其他會存取期交所、證交所、櫃買中心、公開資訊觀測站的收集程式同時執行。

### `deriv-derive` 重建的資料表

三個資料表每次整批刪除再寫入（同一個交易內），重複執行結果相同。

1. `security_names`：由官方行情庫 `records`（`kind='quote'`）的 `name`、`market` 取得，每個代號中同一個（市場、名稱）連續出現的區間為一列；沒有名稱的紀錄略過。行情庫約 26 GB，只做一次依代號與日期排序的串流掃描，摘要會列出掃描秒數。
2. `contract_map`：`large_trader` 中每個（交易日, 契約）一列。
   - 名稱鍵：契約名稱去掉所有空白，再去掉開頭的「小型」與結尾的「期貨」。證券名稱同樣去掉所有空白，並去掉結尾的一個 `*`（行情庫的證券名稱是目前名稱，期交所契約名稱是當時名稱，所以改名的證券要靠下一點的代號傳遞）。
   - `same_day`：只有一個代號在該交易日的名稱區間內與名稱鍵相同。同日有兩個以上代號時為 `ambiguous`（標的為 NULL）。
   - `near_365`：同日沒有相符時，取 ±365 日內有相同名稱區間的代號，距離最近的一個；距離相同的並列為 `unmapped`。
   - 其餘為 `unmapped`（標的為 NULL）。
   - `code_propagated`（上述逐日對照之後）：同一個契約代號（`contract`）中，以 `same_day` 或 `near_365` 對照到的列只有一個標的時，該代號所有 `unmapped`、`ambiguous` 的列都設為這個標的。有兩個以上標的時不傳遞，這些列維持原狀，並把該代號列在摘要的 `contract_map_conflicts`（`code`、`symbols`、`names`、`first_date`、`last_date`）。標準契約與小型契約是不同代號，各自獨立。已有 `same_day`、`near_365` 的列不會被覆蓋。摘要的 `contract_map_by_method` 是各 `match_method` 的列數。
   - `quote_contract`：契約代號加 `F` 在當日 `fut_daily` 中存在時（`quote_match=suffix_F`）；否則代號本身存在時（`same`）；都沒有則為 NULL（`none`）。
3. `adjust_events`：`fut_daily` 中符合 `^[A-Z]{2}[0-9]$` 且「前兩碼加 `F`」也出現在 `fut_daily` 的契約代號，視為調整後契約。只用「一般」時段，把同一代號出現的交易日連成區間；中間相隔超過 5 個 `fut_daily` 交易日（`trade_date` 的不重複值）就是新事件。`effective_date` 為區間第一天，`last_date` 為最後一天。

### `deriv-report` 內容

- 每個有 `trade_date` 的資料集（`fut_daily`、`large_trader`、各市場的 `warrant_daily` 與 `oddlot_daily`），對資料範圍內每個日曆交易日計算列數：
  - 期貨表用上市日曆，市場表用各自市場的日曆，盤中零股只算 2020-10-26 起；
  - 每年的天數、列數最小值／中位數／最大值（只算有資料的日子）、缺漏天數、不在日曆內的有資料天數（`extra_days`）；
  - 缺漏日分三類：`audit_empty`（該日所屬的請求單位官方回應為空）、`finished_without_rows`（所屬單位已完成但這一天沒有列）、`not_downloaded`（沒有單位，或單位尚未完成）。
- 每個欄位每年的空值率。
- `contract_map` 覆蓋率：每年已對照的（交易日, 契約）比例，以及以 `fut_daily` 一般時段成交量（對照到的行情代號、所有到期月，不含跨月價差列）加權的比例；列出未對照契約的名稱、天數與總成交量（每年最多 200 筆）。
- 權證條款覆蓋率：每年每市場，`warrant_daily` 的每一列對照到一筆條款：同市場、代號（`warrant_terms.code` 去掉結尾小寫字母後）相同、且結束日（`last_trade_date`，為空時用 `expiry`）不早於該日的條款中，結束日最小者（相同時取代號較大者；兩者都空的條款不列入）。只有在該條款的 `list_date` 有效（不晚於結束日）時，才要求 `list_date <= trade_date`。輸出對照列的成交金額占比、未對照的不重複代號數，以及 `invalid_list_date_rows`（`list_date` 無效且結束日在該年的條款列數）。
- 指定 `--counts-only-from` 後：該日期當天與之後的資料只輸出列數與缺漏日；空值率與兩項覆蓋率只用該日期之前的資料計算，沒有任何較早資料的年度不會出現這些欄位。

## 4. 資料表欄位

| 資料表 | 欄位 | 鍵 |
|---|---|---|
| `fut_daily` | `trade_date, contract, expiry, session(一般/盤後), open, high, low, close, change, volume, settle, open_interest, best_bid, best_ask, hist_high, hist_low, halted, spread_volume` | `(trade_date, contract, expiry, session)` |
| `large_trader` | `trade_date, contract, contract_name, expiry, trader_type(0/1), top5_buy, top5_sell, top10_buy, top10_sell, market_oi` | `(trade_date, contract, expiry, trader_type)` |
| `contract_map` | `trade_date, contract, quote_contract, underlying_symbol, match_method, contract_name, quote_match` | `(trade_date, contract)` |
| `security_names` | `symbol, market, name, first_date, last_date` | `(symbol, market, name, first_date)` |
| `adjust_events` | `prefix, adjusted_code, effective_date, last_date` | `(adjusted_code, effective_date)` |
| `contract_adjust` | `announce_date, title, contract_codes, action(調整/停止交易)` | `(announce_date, title)` |
| `warrant_daily` | `trade_date, market, code, name, volume, trades, amount, open, high, low, close, best_bid, best_bid_vol, best_ask, best_ask_vol` | `(trade_date, market, code)` |
| `warrant_terms` | `market, code, name, issuer, wtype, quote_method, list_date, exercise_start, last_trade_date, expiry, settle_method, issue_units, underlying_symbol, underlying_name, ratio_latest, strike_orig, upper_orig, lower_orig, strike_latest, upper_latest, lower_latest` | `(market, code, list_date)` |
| `oddlot_daily` | `trade_date, market, symbol, name, volume, trades, amount, first, last, high, low, best_bid, best_bid_vol, best_ask, best_ask_vol` | `(trade_date, market, symbol)` |

- 日期為 `YYYY-MM-DD`；`market` 為 `twse` 或 `tpex`。
- `fut_daily` 含跨月價差列（`expiry` 帶有 `/`），其 `volume` 是價差委託的成交量，彙總成交量時要排除。
- `match_method`：`same_day`、`near_365`、`code_propagated`、`ambiguous`、`unmapped`。`quote_match`：`suffix_F`、`same`、`none`。
- `security_names` 與 `adjust_events` 的 `last_date` 是資料庫中最後一次出現的日期。

## 5. 讀取

```python
from quant_research.taiwan.derivatives.read import load

rows = load(
    "<資料根目錄>",
    "fut_daily",
    end="YYYY-MM-DD",  # 必填的關鍵字參數，回傳日期 <= end 的列
    start="YYYY-MM-DD",  # 選填
    symbols=["CDF"],  # 選填：依契約、代號或證券代號篩選
)
```

- `end` 必填，沒有給會丟出 `TypeError`；格式錯誤或 `start` 晚於 `end` 會丟出 `ValueError`。
- 日期欄位：多數表是 `trade_date`；`warrant_terms` 是 `list_date`；`contract_adjust` 是 `announce_date`；`security_names` 與 `adjust_events` 分別是 `first_date` 與 `effective_date`，且回傳的 `last_date` 不會晚於 `end`。
- `symbols` 對 `contract_adjust` 比對標題中出現的任一契約代號。
- 以唯讀方式開啟資料庫；資料表不存在時明確失敗。
- 全期間的權證與零股資料量很大（上億列），請用 `symbols` 或較短的期間分批讀取。

## 6. 停止條件

| 狀況 | 行為 | 處理 |
|---|---|---|
| 格式不符：表頭、欄位數、日期、重複鍵 | 該請求單位標為 `failed`，其他單位繼續 | 檢查原始檔（`raw/`）；若官方改了格式，先改解析器，再執行 `deriv-resume` |
| 暫時性的網路錯誤 | 該單位最多嘗試 3 次，間隔遞增 | 仍失敗則為 `failed`，之後 `deriv-resume` |
| HTTP 403、429 或「查詢過於頻繁」「驗證碼」類回應 | 該來源暫停 30 分鐘並寫入 `source_blocks`；連續 2 次就停止，執行狀態為 `blocked` | 等待之後執行 `deriv-resume`；不要在迴圈中反覆重試 |
| 已有另一個寫入類指令 | 結束碼 75 | 等它結束 |

- 官方回應為空的單位標為 `empty`，視為已完成；`deriv-report` 的缺漏日會把它們分開列出。
- 執行狀態不是 `completed` 時，先看 `deriv-status` 的 `failed` 與 `active_blocks`，處理完再繼續。

## 7. 已知限制

- **契約調整公告**只保留約最近 13 個月，歷史公告日無法回補；`contract_adjust` 因此只涵蓋近期。
- **調整後契約**由契約代號辨認（見 `adjust_events`），不是由公告取得；代號規則（兩個字母加一位數字，且有對應的 `F` 代號）是依資料觀察的推定。
- **盤中零股**只有 2020-10-26 起；更早的日期沒有資料，也不會請求。
- **上櫃權證的買賣最後量**（`best_bid_vol`、`best_ask_vol`）只有 2020-05 起；更早的表頭沒有這兩欄，值為 NULL。
- **`warrant_terms` 的 `*_latest` 欄位**（`ratio_latest`、`strike_latest`、`upper_latest`、`lower_latest`）是下載當時的值，不是歷史值；`*_orig` 為發行時的值。
- **公開資訊觀測站的在市權證頁面**反映執行當天的在市清單；每次 `deriv-backfill` 都會重新取得（舊的原始檔保留）。權證到期後，該列在在市清單消失，要等回補涵蓋該到期月份（結束月與前一個月每次會重新請求）才會由「已到期」查詢取得。
- **權證列的篩選**：證交所全部證券行情只存權證列（代號規則：6 碼、開頭為 0，或 5 碼加 1 個字母）；對不到 `warrant_terms` 的代號列在覆蓋率報告中。
- **名稱對照**：`contract_map` 以正規化後的契約名稱與證券名稱完全相符對照（再加同代號傳遞），改名、同名與名稱中的特殊字元都可能造成 `ambiguous` 或 `unmapped`；`near_365` 可能使用交易日之後出現的名稱（±365 日）。
- **上櫃權證條款的上市日**：`warrant_terms` 中有 36,281 列上櫃權證（最後交易日在 2017 至 2023 年）的 `list_date` 都是 2023-12-26，晚於其 `last_trade_date`；這是公開資訊觀測站官方資料中的預留值，不是實際上市日，其中許多列的 `exercise_start` 也在 2023 年。證交所列沒有這種情形。因此以 `list_date` 篩選會漏掉這些權證；覆蓋率報告改用最後交易日對照（見第 3 節），`list_date` 晚於結束日時不使用。使用者自行對照時請做同樣處理。
- **權證類別**：`warrant_terms.wtype` 只有 `認購` 與 `認售`，不區分牛熊證。牛熊證請由代號辨認：去掉結尾小寫字母後，最後一碼為 `C`（牛證）、`B`（熊證），或 `X`、`Y`（展延型牛熊證）。
- **指數與商品類契約**沒有對應的證券，會出現在 `unmapped`。
- **日曆**取自快取中觀察到的交易日，不是官方日曆；期貨表用上市日曆，期交所與證交所休市日不同時會出現缺漏日或 `extra_days`。
- **修訂**：已完成的單位不會重抓，官方事後的修訂偵測不到。
- 全量回補約 5,500 個請求，預估數小時；上市每日行情（`type=ALL`）的原始檔最大，先確認磁碟空間。
