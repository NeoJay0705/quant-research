# 資料根目錄搬回專案（data-root-relocation）任務

設計：`docs/20261217T2230-data-root-relocation-design.md`。依序執行，前一個任務通過驗收後才開始下一個。

| 任務 | 執行者 | 內容 | 驗收 | commit |
|---|---|---|---|---|
| T1 | system-execution-agent | 程式與測試（D1、D2）、R7 的 git 追蹤文件；不動資料 | V1、V2、V3、V7；git diff 只包含指定檔案 | 1 個 commit（main agent 做資安檢查後提交） |
| T2 | system-execution-agent-gemini | 搬移前先記錄 `quant-data --root <舊路徑> status` 輸出；搬移（D3）；更新被 git 忽略的 config 與 runbook | V4、V5、V6 | 無（資料與 ignored 檔） |
| T3 | review-agent-gemini | 依需求文件做唯讀 review | 實作與 R1～R9 一致 | 視 review 結果 |
