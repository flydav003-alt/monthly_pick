#!/usr/bin/env python3
"""
步驟 2：把「六門檻」全部量化成 0~100 分，產生統一比較表

用法：  python six_gates.py --data data --out out

設計原則
  1. 每一門檻由 3~5 個「可計算的代理指標」組成
  2. 每個指標在每個月底，於同一批股票中做「橫斷面百分位排名」(0~100，越高越好)
     -> 六門檻就在同一把尺上，可以直接比較
  3. 門檻分數 = 其指標分數的平均
  4. 點時間(point-in-time)：只使用當時已公告的資料
       財報：Q1 5/16、Q2 8/15、Q3 11/15、Q4 隔年 4/1 之後才算已知（法定公告期限後一天）
       月營收：次月 11 日之後才算已知
"""
import argparse
import re
from pathlib import Path

import numpy as np
import pandas as pd

GATE_NAMES = {
    "g1": "1 真實需求",
    "g2": "2 單位經濟",
    "g3": "3 現金流",
    "g4": "4 護城河/利潤歸屬",
    "g5": "5 成長跑道",
    "g6": "6 估值安全邊際",
}
# (指標, 方向)  +1=越大越好  -1=越小越好
GATES = {
    "g1": [("yoy_3m", 1), ("yoy_12m", 1), ("pos12", 1)],
    "g2": [("gm_ttm", 1), ("om_ttm", 1), ("gm_chg", 1), ("incr_margin", 1)],
    "g3": [("cfo_ni", 1), ("fcf_margin", 1), ("cfo_rev", 1)],
    "g4": [("roic", 1), ("gm_std12", -1), ("moat_excess8", 1)],
    "g5": [("rev_cagr3", 1), ("roe", 1), ("pos8", 1), ("size_room", 1)],
    "g6": [("ey", 1), ("pe_pct_own", -1), ("peg", -1)],
}
METRIC_ZH = {
    "yoy_3m": "近3月營收年增", "yoy_12m": "近12月營收年增", "pos12": "近12月年增為正的月數占比",
    "gm_ttm": "毛利率(TTM)", "om_ttm": "營業利益率(TTM)", "gm_chg": "毛利率年變動", "incr_margin": "增量營業利益率",
    "cfo_ni": "營業現金流/稅後淨利", "fcf_margin": "自由現金流率", "cfo_rev": "營業現金流/營收",
    "roic": "ROIC(近似)", "gm_std12": "毛利率12季波動(低好)", "moat_excess8": "近8季營益率勝過同業中位數比例",
    "rev_cagr3": "營收3年CAGR", "roe": "ROE", "pos8": "近8季營收年增為正占比", "size_room": "規模空間(營收越小越有空間)",
    "ey": "盈餘殖利率(1/PE)", "pe_pct_own": "PE 在自身3年歷史分位(低好)", "peg": "PEG(低好)",
}

# 財報欄位對應：先精確比對，再用正規表示式；找不到會在報告中標示 MISSING
CANDS = {
    "inc": {
        "rev": ["Revenue"], "gp": ["GrossProfit"], "oi": ["OperatingIncome"],
        "ni": ["EquityAttributableToOwnersOfParent", "IncomeAfterTaxes", "NetIncome"],
        "eps": ["EPS"],
    },
    "bs": {
        "equity": ["EquityAttributableToOwnersOfParent", "Equity"], "assets": ["TotalAssets"],
        "cash": ["CashAndCashEquivalents"],
        "debt": ["ShorttermBorrowings", "LongtermBorrowings", "BondsPayable", "LongtermLiabilitiesCurrentPortion"],
    },
    "cf": {
        "cfo": ["CashFlowsFromOperatingActivities", "NetCashInflowFromOperatingActivities"],
        "capex": ["PropertyAndPlantAndEquipment"],
    },
}


# ───────────────────────── 工具 ─────────────────────────
def resolve(cols, cands, summed=False):
    """回傳依候選順序排列的欄位名（大小寫不拘）；非加總型會依序遞補缺值。"""
    low = {c.lower(): c for c in cols}
    names = []
    for c in cands:
        n = low.get(c.lower())
        if n and n not in names:
            names.append(n)
    return names


def wide(df):
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df["stock_id"] = df["stock_id"].astype(str)
    df = df[~df["type"].astype(str).str.endswith("_per")]
    w = df.pivot_table(index=["stock_id", "date"], columns="type", values="value", aggfunc="last")
    return w.reset_index()


def extract(w, spec, sheet, maps):
    out = pd.DataFrame({"stock_id": w["stock_id"], "date": w["date"]})
    cols = [c for c in w.columns if c not in ("stock_id", "date")]
    for k, c in spec.items():
        names = resolve(cols, c, summed=(k == "debt"))
        maps[f"{sheet}.{k}"] = names
        if not names:
            out[k] = np.nan
        elif k == "debt":
            out[k] = w[names].sum(axis=1, min_count=1)
        else:
            out[k] = w[names].bfill(axis=1).iloc[:, 0]
    return out


def is_cumulative(df, col):
    """用 Q4/Q1 的中位數判斷該表是否為「年初至今累計」。"""
    t = df[["stock_id", "date", col]].dropna().copy()
    t["y"] = t["date"].dt.year
    t["m"] = t["date"].dt.month
    q1 = t[t.m == 3].set_index(["stock_id", "y"])[col]
    q4 = t[t.m == 12].set_index(["stock_id", "y"])[col]
    j = pd.concat([q1, q4], axis=1, keys=["q1", "q4"]).dropna()
    j = j[j.q1.abs() > 0]
    if len(j) < 10:
        return False
    return float((j.q4.abs() / j.q1.abs()).median()) > 2.0


def to_single(df, cols):
    """累計值轉單季：同年內相鄰季度相減（Q1 保持原值）。"""
    df = df.sort_values(["stock_id", "date"]).copy()
    df["y"] = df["date"].dt.year
    prev_date = df.groupby(["stock_id", "y"])["date"].shift(1)
    ok = (df["date"].dt.month == 3) | (
        prev_date.notna() & ((df["date"].dt.month - prev_date.dt.month) == 3)
    )
    for c in cols:
        d = df.groupby(["stock_id", "y"])[c].diff()
        df[c] = np.where(df["date"].dt.month == 3, df[c], np.where(ok, d, np.nan))
    return df.drop(columns="y")


def fin_avail(qend):
    y, m = qend.year, qend.month
    if m == 3:
        return pd.Timestamp(y, 5, 16)
    if m == 6:
        return pd.Timestamp(y, 8, 15)
    if m == 9:
        return pd.Timestamp(y, 11, 15)
    return pd.Timestamp(y + 1, 4, 1)


# ───────────────────────── 季度指標 ─────────────────────────
def quarterly_features(inc, bs, cf, report):
    maps = {}
    i = extract(wide(inc), CANDS["inc"], "inc", maps)
    b = extract(wide(bs), CANDS["bs"], "bs", maps)
    c = extract(wide(cf), CANDS["cf"], "cf", maps)

    def prep(name, df, col, flows):
        cum = is_cumulative(df, col)
        report.append(f"{name} 判定為{'累計值 -> 已轉單季' if cum else '單季值'}")
        return to_single(df, flows) if cum else df.sort_values(["stock_id", "date"])

    i = prep("損益表", i, "rev", ["rev", "gp", "oi", "ni", "eps"])
    c = prep("現金流量表", c, "cfo", ["cfo", "capex"])

    q = i.merge(b, on=["stock_id", "date"], how="outer").merge(c, on=["stock_id", "date"], how="outer")
    q = q.sort_values(["stock_id", "date"])
    report.append("欄位對應：")
    for k, v in maps.items():
        report.append(f"   {k:14s} -> {v if v else 'MISSING'}")

    parts = []
    for sid, g in q.groupby("stock_id"):
        g = g.dropna(subset=["date"]).copy()
        g["p"] = g["date"].dt.to_period("Q")
        g = g.drop_duplicates("p", keep="last").set_index("p")
        full = pd.period_range(g.index.min(), g.index.max(), freq="Q")
        g = g.reindex(full)

        def ttm(s):
            return s.rolling(4, min_periods=4).sum()

        r = g["rev"]
        rev_t, gp_t, oi_t, ni_t = ttm(r), ttm(g["gp"]), ttm(g["oi"]), ttm(g["ni"])
        eps_t, cfo_t = ttm(g["eps"]), ttm(g["cfo"])
        capex_t = ttm(g["capex"].abs())

        gm_ttm = gp_t / rev_t
        om_ttm = oi_t / rev_t
        d_rev = rev_t - rev_t.shift(4)
        d_oi = oi_t - oi_t.shift(4)
        im = (d_oi / d_rev).where(d_rev.abs() > 0.05 * rev_t.shift(4).abs(), om_ttm).clip(-1, 1.5)
        eq = g["equity"]
        debt = g["debt"].fillna(0)
        ic = (eq + debt).where((eq + debt) > 0)
        yq = r / r.shift(4) - 1
        pos8 = (yq > 0).astype(float).where(yq.notna()).rolling(8, min_periods=6).mean()
        f = pd.DataFrame(
            {
                "gm_ttm": gm_ttm,
                "om_ttm": om_ttm,
                "gm_chg": gm_ttm - gm_ttm.shift(4),
                "incr_margin": im,
                "cfo_ni": (cfo_t / ni_t).where(ni_t > 0).clip(-1, 3),
                "cfo_rev": cfo_t / rev_t,
                "fcf_margin": (cfo_t - capex_t) / rev_t,
                "gm_std12": (g["gp"] / r).rolling(12, min_periods=8).std(),
                "roic": (oi_t * 0.8) / ic,
                "roe": ni_t / eq.where(eq > 0),
                "pos8": pos8,
                "eps_ttm": eps_t,
                "om_q": g["oi"] / r,
                "rev_ttm": rev_t,
            }
        )
        f["stock_id"] = sid
        f["qp"] = full
        parts.append(f.reset_index(drop=True))
    F = pd.concat(parts, ignore_index=True)
    med = F.groupby("qp")["om_q"].transform("median")
    F["above"] = (F["om_q"] > med).astype(float).where(F["om_q"].notna())
    F["moat_excess8"] = F.groupby("stock_id")["above"].transform(lambda s: s.rolling(8, min_periods=6).mean())
    F["qdate"] = F["qp"].apply(lambda p: p.end_time.normalize())
    F["avail"] = F["qdate"].apply(fin_avail)
    return F.drop(columns=["above", "om_q", "qp"]).sort_values("avail")


# ───────────────────────── 月營收指標 ─────────────────────────
def monthly_features(rev):
    rev = rev.copy()
    rev["stock_id"] = rev["stock_id"].astype(str)
    rev["p"] = pd.PeriodIndex.from_fields(year=rev["revenue_year"].astype(int), month=rev["revenue_month"].astype(int), freq="M")
    parts = []
    for sid, g in rev.groupby("stock_id"):
        g = g.drop_duplicates("p", keep="last").set_index("p").sort_index()
        r = g["revenue"].reindex(pd.period_range(g.index.min(), g.index.max(), freq="M")).astype(float)
        r3 = r.rolling(3, min_periods=3).sum()
        r12 = r.rolling(12, min_periods=12).sum()
        yoy = r / r.shift(12) - 1
        f = pd.DataFrame(
            {
                "yoy_3m": r3 / r3.shift(12) - 1,
                "yoy_12m": r12 / r12.shift(12) - 1,
                "pos12": (yoy > 0).astype(float).where(yoy.notna()).rolling(12, min_periods=9).mean(),
                "rev_cagr3": ((r12 / r12.shift(36)).where(r12.shift(36) > 0)) ** (1 / 3) - 1,
            }
        )
        f["stock_id"] = sid
        f["mavail"] = [(p + 1).start_time + pd.Timedelta(days=10) for p in f.index]  # 次月11日
        parts.append(f.reset_index(drop=True))
    return pd.concat(parts, ignore_index=True).sort_values("mavail")


# ───────────────────────── 組合 ─────────────────────────
def pct_score(panel, col, sign, min_n=15):
    x = panel[col] * sign
    rk = x.groupby(panel["date"]).rank(pct=True) * 100
    cnt = x.groupby(panel["date"]).transform("count")
    return rk.where(cnt >= min_n)


def csvpath(data: Path, name: str) -> Path:
    p = data / f"{name}.csv"
    return p if p.exists() else data / f"{name}.csv.gz"


def build_panel(data: Path, report, day=0, append_last=False):
    px = pd.read_csv(csvpath(data, "prices"), parse_dates=["date"], dtype={"stock_id": str})
    px = px.drop_duplicates(["date", "stock_id"], keep="last")
    raw = px.pivot(index="date", columns="stock_id", values="close").sort_index()
    cal = pd.Series(raw.index, index=raw.index)
    if day:  # 每月「第 day 日(含)之後的第一個交易日」，用來配合月營收公告後換股
        sel = cal[cal.dt.day >= day]
        reb = sel.groupby(sel.dt.to_period("M")).min().tolist()
    else:
        reb = cal.groupby(raw.index.to_period("M")).max().tolist()  # 每月最後交易日
    if append_last and raw.index.max() not in reb:  # 以最新交易日當作「本月訊號日」
        reb = reb + [raw.index.max()]
    rawf = raw.ffill(limit=5).loc[reb]
    grid = rawf.stack().rename("close").reset_index()
    grid.columns = ["date", "stock_id", "close"]
    grid = grid.sort_values("date")

    Q = quarterly_features(
        pd.read_csv(csvpath(data, "income"), dtype={"stock_id": str}),
        pd.read_csv(csvpath(data, "balance"), dtype={"stock_id": str}),
        pd.read_csv(csvpath(data, "cashflow"), dtype={"stock_id": str}),
        report,
    )
    M = monthly_features(pd.read_csv(csvpath(data, "month_revenue"), dtype={"stock_id": str}))

    P = pd.merge_asof(grid, Q, left_on="date", right_on="avail", by="stock_id", direction="backward", tolerance=pd.Timedelta(days=400))
    P = pd.merge_asof(P.sort_values("date"), M, left_on="date", right_on="mavail", by="stock_id", direction="backward", tolerance=pd.Timedelta(days=100))
    P = P.sort_values(["stock_id", "date"]).reset_index(drop=True)

    # 估值與規模
    eps = P["eps_ttm"]
    P["pe"] = (P["close"] / eps).where(eps > 0)
    P["ey"] = eps / P["close"]
    P["pe_pct_own"] = P.groupby("stock_id")["pe"].transform(
        lambda s: s.rolling(36, min_periods=18).apply(
            lambda x: np.nan if np.isnan(x[-1]) or np.isfinite(x).sum() < 12 else float((x[np.isfinite(x)][:-1] < x[-1]).mean()), raw=True
        )
    )
    growth = P["rev_cagr3"].where(P["rev_cagr3"] > 0.03, P["yoy_12m"])
    P["peg"] = (P["pe"] / (growth * 100)).where((growth > 0.03) & (P["pe"] > 0))
    loss = eps.notna() & (eps <= 0)
    P.loc[loss, "pe_pct_own"] = 1.0   # 虧損 = 估值面最不利
    P.loc[loss, "peg"] = 1e6
    P["size_room"] = -np.log(P["rev_ttm"].where(P["rev_ttm"] > 0))

    # 打分
    P = P.sort_values(["date", "stock_id"]).reset_index(drop=True)
    for g, ms in GATES.items():
        sc = pd.concat([pct_score(P, m, s).rename(m) for m, s in ms], axis=1)
        need = int(np.ceil(len(ms) / 2))
        P[g] = sc.mean(axis=1).where(sc.notna().sum(axis=1) >= need)
        for m in sc.columns:
            P[f"s_{m}"] = sc[m]
    gcols = list(GATES)
    P["composite"] = P[gcols].mean(axis=1).where(P[gcols].notna().sum(axis=1) >= 5)
    P["npass60"] = (P[gcols] >= 60).sum(axis=1).where(P[gcols].notna().all(axis=1))
    return P


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--out", default="out")
    ap.add_argument("--day", type=int, default=0, help="0=每月最後交易日；11=每月11日後第一個交易日")
    a = ap.parse_args()
    data, out = Path(a.data), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    report = []
    P = build_panel(data, report, a.day)
    uni = pd.read_csv(csvpath(data, "universe"), dtype={"stock_id": str})
    P = P.merge(uni[["stock_id", "name"]], on="stock_id", how="left")
    P.to_csv(out / "gates_panel.csv", index=False, encoding="utf-8-sig")

    last = P[P["date"] == P["date"].max()].dropna(subset=["composite"]).sort_values("composite", ascending=False)
    cols = ["stock_id", "name", "close", *GATES, "composite", "npass60", "pe"]
    last[cols].rename(columns=GATE_NAMES).to_csv(out / "latest_comparison.csv", index=False, encoding="utf-8-sig")

    cov = P.groupby("date")[list(GATES)].apply(lambda d: d.notna().mean())
    report.append("")
    report.append(f"面板：{P['date'].min().date()} ~ {P['date'].max().date()}，{P['stock_id'].nunique()} 檔，{P['date'].nunique()} 個月底")
    report.append("各門檻近 12 個月平均覆蓋率（有分數的股票比例）：")
    for g in GATES:
        report.append(f"   {GATE_NAMES[g]:14s} {cov[g].tail(12).mean():.0%}")
    (out / "build_report.txt").write_text("\n".join(report), encoding="utf-8")
    print("\n".join(report))
    print(f"\n已輸出 {out/'gates_panel.csv'} 與 {out/'latest_comparison.csv'}")
    print(last[["stock_id", "name", *GATES, "composite"]].head(15).round(0).to_string(index=False))


if __name__ == "__main__":
    main()
