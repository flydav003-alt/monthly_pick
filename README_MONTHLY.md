# 每月選股報告（規則 B）— 部署說明

## 它做什麼
每月 11 日後自動：更新資料 → 計算六門檻分數 → 套用規則 B 取前 3 名 → 產生 HTML 報告（`docs/index.html`），
並與上月名單比較，告訴你「賣出 / 續抱 / 買進」。

規則 B = 2×營收加速 + 現金流 + 估值便宜 + 價格動能；每月以新的前 3 名取代舊持股；不設停損。

## 部署到 GitHub（一次性，約 10 分鐘）
1. 在 GitHub 建一個新 repo（建議 Private；Pages 公開頁面需要 Public 或付費方案，Private 也可只在本機開 `docs/index.html`）。
2. 把本資料夾全部內容上傳（含 `cache/` 約 18 MB、`.github/workflows/monthly.yml`）。
3. Repo → Settings → Secrets and variables → Actions → New repository secret
   - Name：`FINMIND_TOKEN`　Value：你的 FinMind token
4. （選用）Settings → Pages → Source 選 `Deploy from a branch`，Branch 選 `main` /`docs`，就能用網址看報告。
5. Actions 分頁 → monthly-pick → Run workflow，先手動跑一次測試（第一次約 1 小時，之後每月約 1 小時；季報後那個月會更久，最久約 3 小時）。

之後自動執行（台灣時間 18:30）：每月 11~14 日 + 每週六。
- 平常週六：只更新股價與加權指數，刷新首頁的「趨勢燈號」並寫入 `docs/regime_history.csv`（數分鐘）。
- 每月 11 日（11~14 日皆會嘗試，當月出完就略過）：自動出完整月報（更新財報、月營收、前 3 名、歷史紀錄），並提交 `cache/`。11 日若是週末，訊號日要等到下一個交易日，會在 12~14 日自動補出。

## 每月怎麼用
- 11 日之後打開報告 → 看「本月該買什麼」與「換股指令」→ 下一個交易日操作 → 三檔等權。
- 可以隨時在本機預覽：`python monthly_pick.py --cache cache --out docs --no-fetch`

## 更換股票池
`cache/universe.csv.gz` 的 `stock_id, name` 就是股票池。要擴大樣本時，用 `fetch_data.py --xlsx 新名單.xlsx` 抓資料，
再 `python update_data.py --bootstrap DATA` 重建快取。

## 資料與時點假設
- 財報：Q1 5/16、Q2 8/15、Q3 11/15、Q4 隔年 4/1 之後才視為已知（法定公告期限後一天）
- 月營收：次月 11 日後視為已知
- 股價：Yahoo Finance（還原權息），成交值 = 收盤價 × 成交量

## 限制
- 回測年化約 65% 是事後挑出的最佳組合，合理期望約 25%~35%，最大回落可能超過 50%。
- Yahoo 偶爾會擋 GitHub 的 IP；若股價沒更新成功，程式會中止，避免用舊資料出報告。
- 報告是機械式排名，不是投資建議。

## 歷史換股紀錄（新增）
- 報告在「前 10 名」與「回測摘要」之間新增「歷史換股紀錄」：最近 3 期展開，更早的折疊；每期含訊號日、入場/出場日、入場價、出場價、報酬。
- 標籤：「實際記錄」（docs/picks_history.csv）／「回測模擬・未購買」／「持有中」。模擬只補在第一筆實際記錄之前。
- 報酬以還原股價計算，不含手續費與交易稅。

## 資料庫（cache/）
- cache/ 內是已抓好的財報、月營收、股價（約 18MB）。保留它，之後只會增量更新，不必重抓全部資料。
- 本機執行：run_monthly.bat（填 token）。GitHub Actions 會自動 commit cache 與 docs。

## 趨勢燈號（A′）
- 規則：股池等權指數 > 120 日線，**或**加權指數 > 120 日線 → 任一成立就持有；兩者都跌破 → 空手（當天收盤出場）。空手後任一條站回（轉黃或綠），要**連續 2 個交易日**都站穩，第 2 天收盤才回場；確認期間仍空手，中途又跌破就重算。回測：年化約 68%、最大回落約 −45%、每年進出約 4.8 次（不確認約 7 次）。
- 綠燈＝兩條都站上；黃燈＝只剩一條站上（仍持有）；紅燈＝都跌破（空手，月報名單僅供觀察）。
- 首頁 `index.html` 的燈號區塊每週更新；單獨頁面是 `docs/regime.html`。
- 第一次升級：Actions 手動執行 workflow（force 填 false 即可），首頁若沒有燈號區塊會自動重出一次完整頁。

## 族群分類（groups.csv）
- `groups.csv`（stock_id, group）是人工分類，把「半導體業」拆成記憶體 IC / 記憶體模組 / 封測 / IC 設計各類 / 設備材料等，其餘產業也有分類。約 384 檔有分類，沒分類的沿用 FinMind 產業別。
- 可直接用 Excel 編輯後覆蓋；月報的卡片、前 10 名表與「同族群集中度」警示都會用它。

## 持股損益追蹤（holdings.csv）
- 專案根目錄的 `holdings.csv` 記錄你的實際買賣（範例見 `holdings_example.csv`）。欄位：stock_id, buy_date, buy_price, shares, sell_date, sell_price, note；shares 可留空。
- 月報與每週更新都會顯示：持有中損益（扣估算手續費與證交稅）、是否仍在前 3 名、紅燈提醒、已結束交易的勝率。

## 通知
- 每次執行（每週六 / 每月 11~14 日 / 手動）都會把 `docs/alert.md` 寫進該次 Actions 的 Summary。
- 燈號改變或新月報出爐時，自動開一則 GitHub Issue（GitHub 會寄信給你；請確認 Watch 設為 All Activity 或 Participating）。
- **直接寄 Email（推薦）**：在 repo → Settings → Secrets and variables → Actions 新增 `MAIL_USER`（你的 Gmail）、`MAIL_APP_PASSWORD`（Google 帳戶的「應用程式密碼」16 碼，需先開兩步驟驗證）、`MAIL_TO`（收件信箱，可省略＝寄給自己）。燈號變化或新月報時寄信，標題 `[選股月報] …`。
- 想收 Telegram：在 repo 的 Secrets 加 `TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`，不設就不發。
- 首頁燈號區塊在燈號改變時會顯示橫幅。

## 績效走勢
- 「歷史換股紀錄」上方有淨值曲線：規則B原版、加燈號、加權指數；粉紅底色為紅燈（空手）期間。

## 策略模擬持倉（自動，非實單）
- 每個交易日收盤後（台灣 18:30）Actions 都會檢查燈號，並重播一次「照策略＋燈號」的模擬交易，不需要手動記錄。
- 規則：月報出爐後的下一個交易日收盤價模擬進場；燈號轉紅，當日收盤價出場；轉回黃/綠後連續 2 個交易日站穩，第 2 天收盤價回場；月報換股時賣出掉出前 3 名的。
- 首頁「策略模擬持倉」顯示目前持有／空手，與今日的模擬進出場；「燈號進出場明細」列出每個月實際的進出場價與出場原因。不看燈號、每月都進場的版本放在摺疊區供對照。
- 有新的模擬進出場時，會寄信 / 開 Issue 通知你（下一個交易日開盤再自行下單）。這是模擬，Actions 不會真的下單。
- 排程：每月 11~14 日（出月報）＋ 平日 18:30（只更新燈號與模擬倉位）。

## 今日一句話 / 實盤追蹤 / 月報目錄 / 通知信
- 首頁最上方「今日一句話」：空手或持有、今天有沒有動作、下次月報日期；資料超過 4 天沒更新會顯示紅色警告。
- 「實盤追蹤」：從第一次實際月報（每月 11 日後）起，追蹤模擬倉位是否偏離回測：近 6 個月相對股池、自高點回落（−36% 注意、−45% 警示）、近 12 筆勝率、連續虧損月數。回測期間的模擬紀錄不計入。
- 「過往月報」：列出 docs/history 內每個月的存檔與當月前 3 名。
- 通知信改為 HTML（燈號、模擬進出場、前 3 名、持股提醒、實盤追蹤警示）；Actions 執行失敗也會寄信並開 Issue。
- 需要 Secrets：MAIL_USER、MAIL_APP_PASSWORD（Gmail 應用程式密碼）、MAIL_TO（可省略）。
