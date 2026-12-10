#!/usr/bin/env python3
"""股池維護：每半年（1、7 月月報日之後）產生「建議新增／剔除」報告。

程式只提案，不會自己改名單：你看完報告，同意的話把 docs/stocks_proposed.xlsx 改名成 stocks.xlsx 覆蓋到 repo 根目錄，
下一次 Actions 會自動補抓新股票資料（update_data.sync_universe）。

規則（全部寫死在下面常數，要調整改這裡）
 新增候選（全市場上市櫃 4 碼普通股，扣掉現有名單、exclude.csv）：
   1. 近 60 日平均成交值 ≥ ADD_MIN_TURNOVER（超冷門股不要）
   2. 股本 ≤ ADD_MAX_CAPITAL（股本太大漲跌幅度小）
   3. 近一年還原報酬 ≥ ADD_MIN_RET_1Y 且日報酬標準差 ≥ ADD_MIN_VOL（長期不動的不要）
   4. 最後一筆股價距今 ≤ 7 天（沒停牌／下市）
   通過者併入現名單用規則 B 計分，綜合分 ≥ ADD_MIN_SCORE 才入榜，取前 ADD_MAX 檔。
 剔除候選（現名單內）：
   停滯：近 2 年與近 1 年還原報酬都低於 REM_MAX_RET（-20%）；或冷門：近 60 日平均成交值 < REM_MIN_TURNOVER；
   或股價資料中斷超過 10 天。
   連續兩次檢查（相隔至少 30 天）都被標記才會列為「建議剔除」；第一次只列為「觀察中」。
   目前模擬持有／本月名單內的股票不會被建議剔除。
"""
import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

ADD_MIN_TURNOVER = 5e7        # 新增：60 日平均成交值（元）
ADD_MAX_CAPITAL = 1e10        # 新增：股本上限（元）＝100 億
ADD_MIN_RET_1Y = 0.10
ADD_MIN_VOL = 0.018
ADD_MIN_SCORE = 80
ADD_MAX = 10
PRE_N = 40                    # 價量篩選後最多進入計分的檔數（依一年報酬排序）
REM_MIN_TURNOVER = 8e6
REM_MAX_RET = -0.20
MIN_GAP_DAYS = 30

BG = "#FCF8F0"


def rd(cache, name):
    return pd.read_csv(Path(cache) / f"{name}.csv.gz", dtype={"stock_id": str})


def turnover60(px):
    d = px.sort_values("date").groupby("stock_id").tail(60)
    return (d["close"] * d["volume"]).groupby(d["stock_id"]).mean()


def check_removals(cache, keep, today):
    px = rd(cache, "prices")
    px["date"] = pd.to_datetime(px["date"])
    u = rd(cache, "universe")
    to = turnover60(px)
    rows = []
    for sid, g in px.sort_values("date").groupby("stock_id"):
        if sid not in set(u["stock_id"]):
            continue
        a = g.set_index("date")["adj_close"].dropna()
        if len(a) < 60:
            rows.append((sid, "資料不足（上市未滿或抓不到）"))
            continue
        why = []
        if (today - a.index[-1]).days > 10:
            why.append(f"股價資料停在 {a.index[-1].date()}（停牌／下市／抓不到）")
        r1 = a.iloc[-1] / a.iloc[max(-250, -len(a))] - 1
        r2 = a.iloc[-1] / a.iloc[max(-500, -len(a))] - 1
        if len(a) >= 250 and r1 < REM_MAX_RET and r2 < REM_MAX_RET:
            why.append(f"停滯：近 1 年 {r1:+.0%}、近 2 年 {r2:+.0%}")
        if to.get(sid, 0) < REM_MIN_TURNOVER:
            why.append(f"冷門：60 日均成交值 {to.get(sid, 0)/1e4:,.0f} 萬")
        if why:
            rows.append((sid, "；".join(why)))
    name = u.set_index("stock_id")["name"].to_dict()
    return [(s, name.get(s, ""), w) for s, w in rows if s not in keep]


def candidate_ids(token, interval, have, excl):
    from fetch_data import finmind
    info = finmind("TaiwanStockInfo", {}, token, interval).drop_duplicates("stock_id")
    info["stock_id"] = info["stock_id"].astype(str)
    info = info[info["stock_id"].str.fullmatch(r"[1-9]\d{3}")]
    info = info[info["type"].isin(["twse", "tpex"])]
    bad = info["industry_category"].astype(str).str.contains("ETF|ETN|受益|存託|Index|大盤|其他", regex=True)
    info = info[~bad & ~info["stock_id"].isin(have | excl)]
    return info[["stock_id", "stock_name", "type", "industry_category"]]


def price_screen(cands, today):
    import yfinance as yf
    out = []
    ids = list(cands["stock_id"])
    mk = cands.set_index("stock_id")["type"].to_dict()
    for i in range(0, len(ids), 80):
        chunk = ids[i:i + 80]
        tick = [s + (".TWO" if mk[s] == "tpex" else ".TW") for s in chunk]
        try:
            d = yf.download(tick, period="2y", auto_adjust=False, progress=False, group_by="column", threads=True)
        except Exception as e:  # noqa
            print("批次下載失敗", e)
            continue
        if d is None or len(d) == 0:
            continue
        for s, t in zip(chunk, tick):
            try:
                close, adj, vol = d["Close"][t].dropna(), d["Adj Close"][t].dropna(), d["Volume"][t].fillna(0)
            except Exception:  # noqa
                continue
            if len(adj) < 250 or (today - adj.index[-1].tz_localize(None)).days > 7:
                continue
            tv = float((close * vol.reindex(close.index).fillna(0)).tail(60).mean())
            r1 = float(adj.iloc[-1] / adj.iloc[-250] - 1)
            vo = float(adj.pct_change().tail(250).std())
            if tv >= ADD_MIN_TURNOVER and r1 >= ADD_MIN_RET_1Y and vo >= ADD_MIN_VOL:
                out.append(dict(stock_id=s, r1=r1, vol=vo, turnover=tv))
    return pd.DataFrame(out)


def capital_filter(df, token, interval):
    from fetch_data import finmind
    keep = []
    for r in df.itertuples():
        try:
            b = finmind("TaiwanStockBalanceSheet", {"data_id": r.stock_id, "start_date": (pd.Timestamp.now() - pd.Timedelta(days=200)).strftime("%Y-%m-%d")}, token, interval)
            c = b[b["type"] == "OrdinaryShare"].sort_values("date")["value"]
            cap = float(c.iloc[-1]) if len(c) else np.nan
        except Exception as e:  # noqa
            print("股本查詢失敗", r.stock_id, e)
            cap = np.nan
        keep.append(cap)
    df = df.assign(capital=keep)
    return df[df["capital"].isna() | (df["capital"] <= ADD_MAX_CAPITAL)]


def score_candidates(cache, fin, token, interval):
    """把候選暫時併入現名單的 cache 複本，用規則 B 一起計分（百分位是跟現名單比）。"""
    import update_data as ud
    import monthly_pick as mp
    tmp = Path(tempfile.mkdtemp())
    for f in Path(cache).glob("*.csv.gz"):
        shutil.copy(f, tmp / f.name)
    u = ud.rd(tmp, "universe")
    add = pd.DataFrame({"stock_id": fin["stock_id"], "name": fin["name"], "industry": "", "market": fin["type"].map({"tpex": "tpex"}).fillna("twse")})
    u = pd.concat([u, add], ignore_index=True)
    ud.wr(tmp, "universe", u)
    for sid in fin["stock_id"]:
        for k, ds in ud.FIN.items():
            df = ud.finmind(ds, {"data_id": sid, "start_date": ud.KEEP_FROM_FIN}, token, interval)
            if len(df):
                df = df[~df["type"].astype(str).str.endswith("_per")]
                df["stock_id"] = sid
                ud.wr(tmp, k, pd.concat([ud.rd(tmp, k), df[["date", "stock_id", "type", "value"]]], ignore_index=True))
        rv = ud.finmind("TaiwanStockMonthRevenue", {"data_id": sid, "start_date": ud.KEEP_FROM_REV}, token, interval)
        if len(rv):
            rv["stock_id"] = sid
            ud.wr(tmp, "month_revenue", pd.concat([ud.rd(tmp, "month_revenue"), rv[["stock_id", "revenue_year", "revenue_month", "revenue"]]], ignore_index=True))
    # 價格：由 yfinance 補抓
    px = ud.rd(tmp, "prices")
    parts = [px]
    for sid, mk in zip(fin["stock_id"], fin["type"]):
        df = ud.yf_download(sid + (".TWO" if mk == "tpex" else ".TW"), ud.KEEP_FROM_PRICE)
        if df is not None and len(df) > 20:
            df["stock_id"] = sid
            df["date"] = df["date"].dt.strftime("%Y-%m-%d")
            df["volume"] = df["volume"].fillna(0).astype("int64")
            parts.append(df[["date", "stock_id", "close", "adj_close", "volume"]])
    ud.wr(tmp, "prices", pd.concat(parts, ignore_index=True))
    P, L, last, *_ = mp.compute(tmp)
    shutil.rmtree(tmp, ignore_errors=True)
    L = L.set_index("stock_id")
    L["rank"] = np.arange(1, len(L) + 1)
    return L.loc[L.index.intersection(fin["stock_id"])], len(L)


def card(title, body, tone):
    col = {"add": "#c0392b", "rem": "#2e7d32", "watch": "#b7791f"}[tone]
    return f'<div style="background:#fff;border-left:5px solid {col};border-radius:10px;padding:12px 16px;margin:12px 0"><h3 style="margin:0 0 8px">{title}</h3>{body}</div>'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default="cache")
    ap.add_argument("--out", default="docs")
    ap.add_argument("--token", default="")
    ap.add_argument("--force", action="store_true", help="不管月份與日期，立刻做一次")
    ap.add_argument("--auto", action="store_true", help="排程模式：只在 1、7 月 11 日後、且本月還沒做過時執行")
    ap.add_argument("--no-add", action="store_true", help="只做剔除檢查（不連網找新增候選）")
    a = ap.parse_args()
    today = pd.Timestamp.now(tz="Asia/Taipei").tz_localize(None).normalize()
    out = Path(a.out)
    (out / "pool_review_new.txt").unlink(missing_ok=True)
    tag = today.strftime("%Y-%m")
    rep_f = out / f"pool_review_{tag}.html"
    if a.auto and not (today.month in (1, 7) and today.day >= 11 and not rep_f.exists()):
        print("非股池檢查期或本期已做過，略過")
        return 0
    cache = Path(a.cache)
    interval = 3600.0 / (580 if a.token else 290)
    stf = Path("stocks.xlsx")
    pool = pd.read_excel(stf, dtype=str) if stf.exists() else rd(cache, "universe")[["stock_id", "name"]]
    pool["stock_id"] = pool["stock_id"].str.strip()
    have = set(pool["stock_id"])
    exf = Path("exclude.csv")
    excl = set(pd.read_csv(exf, dtype=str)["stock_id"]) if exf.exists() else set()
    keepf = out / "sim_open.txt"
    keep = set(keepf.read_text().split()) if keepf.exists() else set()

    # ── 剔除 ──
    st_f = out / "pool_review_state.json"
    state = json.loads(st_f.read_text()) if st_f.exists() else {}
    flagged = check_removals(cache, keep, today)
    new_state, confirmed, watching = {}, [], []
    for sid, nm, why in flagged:
        prev = state.get(sid)
        first = prev["first"] if prev else str(today.date())
        new_state[sid] = dict(first=first, why=why)
        if prev and (today - pd.Timestamp(first)).days >= MIN_GAP_DAYS:
            confirmed.append((sid, nm, why, first))
        else:
            watching.append((sid, nm, why))

    # ── 新增 ──
    adds, n_total, note = pd.DataFrame(), 0, ""
    if not a.no_add:
        try:
            cands = candidate_ids(a.token, interval, have, excl)
            note = f"掃描全市場 {len(cands)} 檔上市櫃普通股（已排除現名單與 exclude.csv）。"
            pre = price_screen(cands, today).sort_values("r1", ascending=False).head(PRE_N + 20)
            pre = capital_filter(pre, a.token, interval).head(PRE_N)
            pre = pre.merge(cands.rename(columns={"stock_name": "name"}), on="stock_id")
            note += f"價量／股本篩選後 {len(pre)} 檔進入規則 B 計分。"
            if len(pre):
                sc, n_total = score_candidates(cache, pre, a.token, interval)
                adds = pre.set_index("stock_id").join(sc[["composite", "rank"]], how="inner")
                adds = adds[adds["composite"] >= ADD_MIN_SCORE].sort_values("composite", ascending=False).head(ADD_MAX).reset_index()
        except Exception as e:  # noqa
            note = f"新增候選這次沒跑成（{type(e).__name__}: {e}）；剔除檢查仍有效。"
            print(note)

    # ── 輸出 ──
    def tbl(rows, heads):
        h = "".join(f"<th>{x}</th>" for x in heads)
        b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
        return f'<table style="width:100%;border-collapse:collapse;font-size:14px"><tr style="text-align:left">{h}</tr>{b}</table>'

    add_rows = [(r.stock_id, r.name, r.industry_category, f"{r.composite:.1f}", f"{r.r1:+.0%}", f"{r.turnover/1e8:.1f} 億",
                 "—" if pd.isna(r.capital) else f"{r.capital/1e8:.0f} 億") for r in adds.itertuples()] if len(adds) else []
    body = f'<div style="font-size:13px;color:#6b6450">檢查日 {today.date()}。{note}</div>'
    body += card(f"★ 建議新增 {len(add_rows)} 檔", (tbl(add_rows, ["代號", "名稱", "產業", "規則B分數", "近一年", "60日均成交值", "股本"]) if add_rows else "這次沒有同時通過價量、股本與分數門檻的股票。")
                 + '<div style="font-size:12px;color:#6b6450;margin-top:6px">候選是從全市場「事後」挑出近一年強的股票，容易追到已經漲完的；請你自己再判斷題材與產業性質，不要照單全收。</div>', "add")
    body += card(f"建議剔除 {len(confirmed)} 檔（已連續兩次被標記）",
                 tbl([(s, n, w, f) for s, n, w, f in confirmed], ["代號", "名稱", "原因", "首次標記"]) if confirmed else "沒有。", "rem")
    body += card(f"觀察中 {len(watching)} 檔（第一次被標記，下次再確認）", tbl(watching, ["代號", "名稱", "原因"]) if watching else "沒有。", "watch")
    html_ = f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>股池檢查 {tag}</title><body style="background:{BG};font-family:-apple-system,\'Noto Sans TC\',sans-serif;max-width:860px;margin:auto;padding:16px;color:#2b2a24"><h2>股池半年檢查 {tag}</h2>{body}<p style="font-size:13px;color:#6b6450">怎麼套用：同意的話，下載 stocks_proposed.xlsx → 改名 stocks.xlsx → 覆蓋 repo 根目錄 → 手動跑一次 Actions（force=true）。不同意就什麼都不用做。</p></body>'
    out.mkdir(exist_ok=True)
    rep_f.write_text(html_, encoding="utf-8")
    st_f.write_text(json.dumps(new_state, ensure_ascii=False, indent=1), encoding="utf-8")

    prop = pool[~pool["stock_id"].isin({s for s, *_ in confirmed})].copy()
    if len(adds):
        prop = pd.concat([prop, pd.DataFrame({"stock_id": adds["stock_id"], "name": adds["name"]})], ignore_index=True)
    cols = [c for c in pool.columns if c in prop.columns]
    prop[cols].to_excel(out / "stocks_proposed.xlsx", index=False)

    md = [f"## 股池半年檢查 {tag}", "", f"- 建議新增 {len(add_rows)} 檔：" + ("、".join(f"{r[0]}{r[1]}（{r[3]}分）" for r in add_rows) or "無"),
          f"- 建議剔除 {len(confirmed)} 檔：" + ("、".join(f"{s}{n}" for s, n, *_ in confirmed) or "無"),
          f"- 觀察中 {len(watching)} 檔：" + ("、".join(f"{s}{n}" for s, n, _ in watching) or "無"), "",
          "完整報告：docs/pool_review_" + tag + ".html；同意請把 docs/stocks_proposed.xlsx 改名為 stocks.xlsx 覆蓋到根目錄，再手動跑一次 Actions（force=true）。"]
    (out / "pool_review.md").write_text("\n".join(md), encoding="utf-8")
    (out / "pool_review_new.txt").write_text("1")
    try:   # 主頁「過往月報」旁的「股池檢查」分頁立刻更新
        import extras as ex
        idx = out / "index.html"
        if idx.exists():
            ex.block_patch(idx, ex.ARCH_START, ex.ARCH_END, ex.archive_html(out))
    except Exception as e:  # noqa
        print("主頁分頁更新失敗（下次排程會補）：", e)
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
