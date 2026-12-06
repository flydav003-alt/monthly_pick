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

之後會在每月 11~14 日（台灣時間 18:30）自動執行；當月報告出完後，其餘天數會自動略過。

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
