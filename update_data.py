#!/usr/bin/env python3
"""
資料快取與每月增量更新（給 monthly_pick.py 與 GitHub Actions 使用）

快取檔（cache/ 資料夾，.csv.gz）
  prices / income / balance / cashflow / month_revenue / universe

  python update_data.py --bootstrap DATA   # 第一次：把你抓好的 DATA 裁成近 7 年並壓縮成 cache/
  python update_data.py --token xxx        # 之後：增量更新（月營收每月、財報只在新季報可用後）
"""
import argparse
import sys
import time
from pathlib import Path

import pandas as pd

from fetch_data import finmind, yf_download

FIN = {"income": "TaiwanStockFinancialStatements", "balance": "TaiwanStockBalanceSheet", "cashflow": "TaiwanStockCashFlowsStatement"}
KEEP_FROM_PRICE = "2019-01-01"
KEEP_FROM_FIN = "2017-10-01"
KEEP_FROM_REV = "2017-01-01"


def rd(cache: Path, name: str, **kw):
    p = cache / f"{name}.csv.gz"
    return pd.read_csv(p, dtype={"stock_id": str}, **kw)


def wr(cache: Path, name: str, df: pd.DataFrame):
    df.to_csv(cache / f"{name}.csv.gz", index=False, compression="gzip", encoding="utf-8")


# ───────────────────────── 第一次：由 DATA 建立快取 ─────────────────────────
def bootstrap(src: Path, cache: Path):
    cache.mkdir(parents=True, exist_ok=True)
    px = pd.read_csv(src / "prices.csv", dtype={"stock_id": str})
    px = px[px["date"] >= KEEP_FROM_PRICE]
    px["volume"] = px["volume"].fillna(0).astype("int64")
    px[["close", "adj_close"]] = px[["close", "adj_close"]].round(4)
    wr(cache, "prices", px[["date", "stock_id", "close", "adj_close", "volume"]])
    for k in FIN:
        d = pd.read_csv(src / f"{k}.csv", dtype={"stock_id": str})
        d = d[d["date"] >= KEEP_FROM_FIN][["date", "stock_id", "type", "value"]]
        wr(cache, k, d)
    r = pd.read_csv(src / "month_revenue.csv", dtype={"stock_id": str})
    r = r[r["revenue_year"] >= int(KEEP_FROM_REV[:4])][["stock_id", "revenue_year", "revenue_month", "revenue"]]
    wr(cache, "month_revenue", r)
    bf = src / "benchmark.csv"
    if bf.exists():
        b = pd.read_csv(bf)
        b = b[(b["ticker"] == "^TWII") & (b["date"] >= KEEP_FROM_PRICE)]
        wr(cache, "benchmark", b[["date", "close", "adj_close"]].round(4))
    u = pd.read_csv(src / "universe.csv", dtype={"stock_id": str})
    for c in ("industry", "market"):
        if c not in u.columns:
            u[c] = ""
    wr(cache, "universe", u[["stock_id", "name", "industry", "market"]])
    for p in sorted(cache.glob("*.gz")):
        print(f"{p.name:24s} {p.stat().st_size/1e6:6.1f} MB")


# ───────────────────────── 增量更新 ─────────────────────────
def expected_quarter(today: pd.Timestamp):
    """今天為止『已過法定公告期限』的最新一季季底（與 six_gates 的點時間假設一致）。"""
    from six_gates import fin_avail

    q = pd.Period(today, freq="Q") - 1
    for _ in range(6):
        qe = q.end_time.normalize()
        if fin_avail(qe) <= today:
            return qe
        q -= 1
    return qe


def update_info(cache, token, interval):
    u = rd(cache, "universe")
    try:
        info = finmind("TaiwanStockInfo", {}, token, interval).drop_duplicates("stock_id")
        info["stock_id"] = info["stock_id"].astype(str)
        m = info.set_index("stock_id")
        u["industry"] = u["stock_id"].map(m["industry_category"]).fillna(u.get("industry", ""))
        u["market"] = u["stock_id"].map(m["type"]).fillna(u.get("market", ""))
        wr(cache, "universe", u)
    except Exception as e:  # noqa
        print("產業別更新失敗(略過)：", e)
    return u


def update_prices(cache, u):
    old = rd(cache, "prices")
    parts = []
    for i, (sid, mk) in enumerate(zip(u["stock_id"], u["market"].fillna("")), 1):
        order = [".TWO", ".TW"] if mk == "tpex" else [".TW", ".TWO"]
        df = None
        for suf in order:
            try:
                df = yf_download(sid + suf, KEEP_FROM_PRICE)
            except Exception as e:  # noqa
                print("  yfinance 失敗", sid + suf, e)
            if df is not None and len(df) > 20:
                break
        if df is None or len(df) < 20:
            parts.append(old[old["stock_id"] == sid])  # 抓不到就保留舊資料
            continue
        df["stock_id"] = sid
        df["date"] = df["date"].dt.strftime("%Y-%m-%d")
        df["volume"] = df["volume"].fillna(0).astype("int64")
        parts.append(df[["date", "stock_id", "close", "adj_close", "volume"]])
        if i % 50 == 0:
            print(f"[price {i}/{len(u)}]")
    wr(cache, "prices", pd.concat(parts, ignore_index=True).round({"close": 4, "adj_close": 4}))


def update_benchmark(cache):
    """加權指數 ^TWII（燈號用）。抓不到就保留舊資料。"""
    p = cache / "benchmark.csv.gz"
    old = pd.read_csv(p) if p.exists() else pd.DataFrame(columns=["date", "close", "adj_close"])
    try:
        df = yf_download("^TWII", KEEP_FROM_PRICE)
    except Exception as e:  # noqa
        print("  ^TWII 抓取失敗：", e)
        df = None
    if df is None or len(df) < 100:
        print("  ^TWII 沿用舊資料")
        return
    df["date"] = df["date"].dt.strftime("%Y-%m-%d")
    wr(cache, "benchmark", df[["date", "close", "adj_close"]].round(4))


def update_revenue(cache, u, token, interval, today):
    r = rd(cache, "month_revenue")
    exp = (today - pd.DateOffset(months=1))
    exp_key = exp.year * 100 + exp.month
    last = (r["revenue_year"] * 100 + r["revenue_month"]).groupby(r["stock_id"]).max()
    new = []
    todo = [s for s in u["stock_id"] if last.get(s, 0) < exp_key]
    print(f"月營收需更新 {len(todo)} 檔（目標月份 {exp_key}）")
    for i, sid in enumerate(todo, 1):
        start = (today - pd.DateOffset(months=5)).strftime("%Y-%m-01")
        df = finmind("TaiwanStockMonthRevenue", {"data_id": sid, "start_date": start}, token, interval)
        if len(df):
            df["stock_id"] = sid
            new.append(df[["stock_id", "revenue_year", "revenue_month", "revenue"]])
        if i % 50 == 0:
            print(f"[revenue {i}/{len(todo)}]")
    if new:
        r = pd.concat([r] + new, ignore_index=True).drop_duplicates(["stock_id", "revenue_year", "revenue_month"], keep="last")
        wr(cache, "month_revenue", r)


def update_financials(cache, u, token, interval, today):
    eq = expected_quarter(today)
    inc = rd(cache, "income")
    last = pd.to_datetime(inc["date"]).groupby(inc["stock_id"]).max()
    todo = [s for s in u["stock_id"] if (s not in last.index) or last[s] < eq]
    print(f"財報目標季 {eq.date()}，需更新 {len(todo)} 檔")
    if not todo:
        return
    start = f"{eq.year - 1}-01-01"
    for k, ds in FIN.items():
        cur = rd(cache, k)
        new = []
        for i, sid in enumerate(todo, 1):
            df = finmind(ds, {"data_id": sid, "start_date": start}, token, interval)
            if len(df):
                df = df[~df["type"].astype(str).str.endswith("_per")]
                df["stock_id"] = sid
                new.append(df[["date", "stock_id", "type", "value"]])
            if i % 50 == 0:
                print(f"[{k} {i}/{len(todo)}]")
        if new:
            cur = pd.concat([cur] + new, ignore_index=True).drop_duplicates(["date", "stock_id", "type"], keep="last")
            wr(cache, k, cur)


def update_all(cache: Path, token: str, today=None, per_hour=0, light=False):
    """light=True：只更新股價與加權指數（每週燈號用，不碰 FinMind，數分鐘即可）。"""
    today = pd.Timestamp(today or pd.Timestamp.now(tz="Asia/Taipei").date())
    interval = 3600.0 / (per_hour or (580 if token else 290))
    u = rd(cache, "universe") if light else update_info(cache, token, interval)
    update_prices(cache, u)
    update_benchmark(cache)
    newest = pd.to_datetime(rd(cache, "prices")["date"]).max()
    if newest < today - pd.Timedelta(days=6):
        raise RuntimeError(f"股價最新只到 {newest.date()}，可能是 Yahoo 擋掉請求；為避免用舊資料選股，已中止")
    if light:
        return
    update_revenue(cache, u, token, interval, today)
    update_financials(cache, u, token, interval, today)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--bootstrap", default="")
    ap.add_argument("--cache", default="cache")
    ap.add_argument("--token", default="")
    a = ap.parse_args()
    if a.bootstrap:
        bootstrap(Path(a.bootstrap), Path(a.cache))
    else:
        update_all(Path(a.cache), a.token)
    sys.exit(0)
