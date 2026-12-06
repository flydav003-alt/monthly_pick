#!/usr/bin/env python3
"""
步驟 1：抓資料（在你自己的電腦上跑）

安裝：  pip install pandas requests yfinance openpyxl
用法：  python fetch_data.py --xlsx 454檔股票_.XLSX --token 你的FinMind_token --out data

資料來源
  - 股價(還原權息)、大盤：yfinance
  - 月營收、損益表、資產負債表、現金流量表：FinMind (https://finmindtrade.com，免費註冊可取得 token)

特色
  - 可中斷續跑：已抓過的股票存在 data/raw/ 下，重跑會自動跳過
  - 依 FinMind 每小時額度自動限速（有 token 約 580 次/小時）
  - 454 檔 x 4 個資料集約 1800 次請求，有 token 約 3 小時，先用 --limit 5 試跑
"""
import argparse
import sys
import time
from pathlib import Path

import pandas as pd
import requests

API = "https://api.finmindtrade.com/api/v4/data"
FIN_SETS = {
    "income": "TaiwanStockFinancialStatements",
    "balance": "TaiwanStockBalanceSheet",
    "cashflow": "TaiwanStockCashFlowsStatement",
    "month_revenue": "TaiwanStockMonthRevenue",
}

_last_call = [0.0]


def finmind(dataset, params, token, interval):
    """呼叫 FinMind，含限速與額度用完時的等待。"""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    q = {"dataset": dataset, **params}
    for attempt in range(60):
        wait = interval - (time.time() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.time()
        try:
            r = requests.get(API, params=q, headers=headers, timeout=60)
        except requests.RequestException as e:
            print(f"   網路錯誤 {e}，10 秒後重試")
            time.sleep(10)
            continue
        if r.status_code == 200:
            j = r.json()
            if j.get("status") == 200:
                return pd.DataFrame(j.get("data", []))
            print(f"   FinMind 回應 {j.get('status')} {j.get('msg')}")
        else:
            print(f"   HTTP {r.status_code}")
        # 額度用完(402/429)就睡 5 分鐘再試
        print("   可能已達每小時額度，等待 5 分鐘後重試 ...")
        time.sleep(300)
    raise RuntimeError(f"{dataset} {params} 多次失敗")


def fetch_fin(ids, start, token, interval, raw: Path):
    total = len(ids) * len(FIN_SETS)
    done = 0
    for key, dataset in FIN_SETS.items():
        d = raw / key
        d.mkdir(parents=True, exist_ok=True)
        for sid in ids:
            done += 1
            f = d / f"{sid}.csv"
            if f.exists():
                continue
            df = finmind(dataset, {"data_id": sid, "start_date": start}, token, interval)
            if "type" in df.columns:  # 去掉財報的百分比欄位，省空間
                df = df[~df["type"].astype(str).str.endswith("_per")]
            df.to_csv(f, index=False)
            if done % 20 == 0:
                print(f"[{done}/{total}] {key} {sid} rows={len(df)}")


def market_map(token, interval):
    try:
        df = finmind("TaiwanStockInfo", {}, token, interval)
        df = df.drop_duplicates("stock_id")
        return dict(zip(df["stock_id"].astype(str), df["type"]))
    except Exception as e:  # noqa
        print("取不到市場別，將逐一嘗試 .TW/.TWO：", e)
        return {}


def yf_download(ticker, start):
    import yfinance as yf

    df = yf.download(ticker, start=start, auto_adjust=False, progress=False, actions=False)
    if df is None or len(df) == 0:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.reset_index().rename(columns={"Date": "date", "Close": "close", "Adj Close": "adj_close", "Volume": "volume"})
    df["date"] = pd.to_datetime(df["date"]).dt.tz_localize(None)
    return df[["date", "close", "adj_close", "volume"]].dropna(subset=["close"])


def fetch_prices(ids, start, mkt, raw: Path):
    d = raw / "prices"
    d.mkdir(parents=True, exist_ok=True)
    for i, sid in enumerate(ids, 1):
        f = d / f"{sid}.csv"
        if f.exists():
            continue
        order = [".TWO", ".TW"] if mkt.get(sid) == "tpex" else [".TW", ".TWO"]
        df = None
        for suf in order:
            try:
                df = yf_download(sid + suf, start)
            except Exception as e:  # noqa
                print("  yfinance 失敗", sid + suf, e)
            if df is not None and len(df) > 20:
                break
        if df is None or len(df) == 0:
            print(f"  ! {sid} 抓不到股價")
            pd.DataFrame(columns=["date", "close", "adj_close", "volume"]).to_csv(f, index=False)
            continue
        df.to_csv(f, index=False)
        if i % 20 == 0:
            print(f"[price {i}/{len(ids)}] {sid} rows={len(df)}")


def merge_all(ids, universe, out: Path, raw: Path):
    # 財報類
    for key in FIN_SETS:
        parts = []
        for sid in ids:
            f = raw / key / f"{sid}.csv"
            if f.exists() and f.stat().st_size > 5:
                df = pd.read_csv(f, dtype={"stock_id": str})
                if len(df):
                    df["stock_id"] = sid
                    parts.append(df)
        pd.concat(parts, ignore_index=True).to_csv(out / f"{key}.csv", index=False)
        print("寫出", key, sum(len(p) for p in parts), "列")
    # 股價
    parts = []
    for sid in ids:
        f = raw / "prices" / f"{sid}.csv"
        if f.exists() and f.stat().st_size > 5:
            df = pd.read_csv(f)
            if len(df):
                df["stock_id"] = sid
                parts.append(df)
    pd.concat(parts, ignore_index=True).to_csv(out / "prices.csv", index=False)
    print("寫出 prices", sum(len(p) for p in parts), "列")
    universe.to_csv(out / "universe.csv", index=False, encoding="utf-8-sig")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--xlsx", required=True)
    ap.add_argument("--token", default="")
    ap.add_argument("--out", default="data")
    ap.add_argument("--start", default="2013-01-01", help="財報與股價起始日")
    ap.add_argument("--limit", type=int, default=0, help="只抓前 N 檔(試跑用)")
    ap.add_argument("--per-hour", type=int, default=0, help="每小時請求上限，預設 有token 580 / 無token 290")
    ap.add_argument("--skip-fin", action="store_true")
    ap.add_argument("--skip-price", action="store_true")
    a = ap.parse_args()

    uni = pd.read_excel(a.xlsx, dtype={"stock_id": str})
    uni["stock_id"] = uni["stock_id"].astype(str).str.strip()
    uni = uni.drop_duplicates("stock_id")
    if a.limit:
        uni = uni.head(a.limit)
    ids = uni["stock_id"].tolist()

    out = Path(a.out)
    raw = out / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    per_hour = a.per_hour or (580 if a.token else 290)
    interval = 3600.0 / per_hour
    print(f"共 {len(ids)} 檔；請求間隔 {interval:.1f}s")
    if not a.skip_fin:
        print(f"財報預估需要約 {len(ids) * 4 * interval / 3600:.1f} 小時（可中斷，重跑會續抓）")

    if not a.skip_price:
        mkt = market_map(a.token, interval)
        fetch_prices(ids, a.start, mkt, raw)
        # 基準：加權指數與 0050
        bench = []
        for t in ["^TWII", "0050.TW"]:
            try:
                b = yf_download(t, a.start)
                if b is not None:
                    b["ticker"] = t
                    bench.append(b)
            except Exception as e:  # noqa
                print("基準抓取失敗", t, e)
        if bench:
            pd.concat(bench).to_csv(out / "benchmark.csv", index=False)
    if not a.skip_fin:
        fetch_fin(ids, a.start, a.token, interval, raw)
    merge_all(ids, uni, out, raw)
    print("完成。資料在", out.resolve(), "，把整個 data 資料夾壓成 zip 上傳給我即可。")


if __name__ == "__main__":
    sys.exit(main())
