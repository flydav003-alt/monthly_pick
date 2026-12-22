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
import requests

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


def sync_universe(cache, token, interval, xlsx=None):
    """依 stocks.xlsx 同步名單：新代號 → 補抓完整歷史（財報、月營收；股價由 update_prices 一併抓）；
    名單內已不存在的代號 → 從 cache 的 universe 移除（歷史資料保留但不再參與選股）。
    stocks.xlsx 不存在或少於 300 檔（疑似誤傳）就不動。"""
    u = rd(cache, "universe")
    xlsx = Path(xlsx) if xlsx else Path(__file__).resolve().parent / "stocks.xlsx"
    if not xlsx.exists():
        return u
    want = pd.read_excel(xlsx, dtype=str)
    want["stock_id"] = want["stock_id"].astype(str).str.strip()
    want = want.drop_duplicates("stock_id")
    if len(want) < 300:
        print(f"stocks.xlsx 只有 {len(want)} 檔，疑似誤傳，名單同步略過")
        return u
    ids = set(want["stock_id"])
    have = set(u["stock_id"])
    new = [x for x in want["stock_id"] if x not in have]
    gone = sorted(have - ids)
    if not new and not gone:
        return u
    print(f"名單同步：新增 {len(new)} 檔 {new[:10]}，移除 {len(gone)} 檔 {gone[:10]}")
    if new:
        nm = want.set_index("stock_id")["name"]
        for sid in new:
            for k, ds in FIN.items():
                df = finmind(ds, {"data_id": sid, "start_date": KEEP_FROM_FIN}, token, interval)
                if len(df):
                    df = df[~df["type"].astype(str).str.endswith("_per")]
                    df["stock_id"] = sid
                    cur = rd(cache, k)
                    cur = pd.concat([cur[cur["stock_id"] != sid], df[["date", "stock_id", "type", "value"]]], ignore_index=True)
                    wr(cache, k, cur)
            rv = finmind("TaiwanStockMonthRevenue", {"data_id": sid, "start_date": KEEP_FROM_REV}, token, interval)
            if len(rv):
                rv["stock_id"] = sid
                cur = rd(cache, "month_revenue")
                cur = pd.concat([cur[cur["stock_id"] != sid], rv[["stock_id", "revenue_year", "revenue_month", "revenue"]]], ignore_index=True)
                wr(cache, "month_revenue", cur)
        add = pd.DataFrame({"stock_id": new, "name": [nm[x] for x in new], "industry": "", "market": ""})
        u = pd.concat([u, add], ignore_index=True)
    if gone:
        u = u[~u["stock_id"].isin(gone)]
    wr(cache, "universe", u)
    Path("sync_changed.txt").write_text("1")  # 讓 workflow 知道 cache 有變、要一起提交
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


def twse_taiex():
    """備援：證交所 OpenAPI 加權指數（當月逐日收盤）。欄位名稱容錯，失敗回傳空表。"""
    url = "https://openapi.twse.com.tw/v1/indicesReport/MI_5MINS_HIST"
    out = []
    try:
        for rec in requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30).json():
            d = next((v for k, v in rec.items() if "date" in k.lower() or "日期" in k), None)
            c = next((v for k, v in rec.items() if "clos" in k.lower() or "收盤" in k), None)
            digits = "".join(ch for ch in str(d) if ch.isdigit())
            if len(digits) == 7:  # 民國年 1151221
                digits = str(int(digits[:3]) + 1911) + digits[3:]
            try:
                day = pd.to_datetime(digits, format="%Y%m%d").strftime("%Y-%m-%d")
                val = float(str(c).replace(",", ""))
            except Exception:  # noqa
                continue
            out.append((day, val, val))
    except Exception as e:  # noqa
        print("  證交所加權指數備援失敗：", e)
    if not out:
        print("  證交所加權指數備援：沒有解析到資料")
    return pd.DataFrame(out, columns=["date", "close", "adj_close"])


def update_benchmark(cache):
    """加權指數 ^TWII（燈號用）。Yahoo 抓 3 次，缺最新幾天用證交所補；舊資料只會增加、不會倒退。"""
    p = cache / "benchmark.csv.gz"
    old = pd.read_csv(p) if p.exists() else pd.DataFrame(columns=["date", "close", "adj_close"])
    df = None
    for k in range(3):
        try:
            df = yf_download("^TWII", KEEP_FROM_PRICE)
        except Exception as e:  # noqa
            print("  ^TWII 抓取失敗：", e)
        if df is not None and len(df) >= 100:
            break
        time.sleep(10 * (k + 1))
    if df is None or len(df) < 100:
        print("  ^TWII Yahoo 三次都失敗")
        df = old.iloc[0:0]
    else:
        df = df[["date", "close", "adj_close"]].copy()
        df["date"] = df["date"].dt.strftime("%Y-%m-%d")
        print(f"  ^TWII Yahoo 最新日 {df['date'].max()}")
    tw = twse_taiex()
    if len(tw):
        print(f"  ^TWII 證交所最新日 {tw['date'].max()}")
    # 同一天以 Yahoo 為準，其次證交所，最後才是舊快取
    frames = [x for x in (old[["date", "close", "adj_close"]], tw, df) if len(x)]
    if not frames:
        return
    m = pd.concat(frames, ignore_index=True).drop_duplicates("date", keep="last").sort_values("date")
    print(f"  ^TWII 寫入最新日 {m['date'].max()}")
    wr(cache, "benchmark", m.round(4))


def data_problem(cache, published=None):
    """燈號要用的資料是否齊全。回傳問題說明；沒問題回傳 None。published＝首頁上次發布的資料日。"""
    u = rd(cache, "universe")
    px = rd(cache, "prices")
    px = px[px["stock_id"].astype(str).isin(set(u["stock_id"].astype(str)))]
    last = str(px["date"].max())[:10]
    cover = px[px["date"].astype(str).str[:10] == last]["stock_id"].nunique() / max(len(u), 1)
    bench = str(rd(cache, "benchmark")["date"].max())[:10]
    if published and last < published:
        return f"股價只到 {last}，比上次發布的 {published} 舊"
    if cover < 0.9:
        return f"{last} 只抓到 {cover:.0%} 股票的股價"
    if bench < last:
        return f"加權指數只到 {bench}，股價已到 {last}"
    return None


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
    u = sync_universe(cache, token, interval)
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
