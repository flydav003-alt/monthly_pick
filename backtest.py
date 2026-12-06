#!/usr/bin/env python3
"""
步驟 3：回測 + 產出 HTML 報告

用法：  python backtest.py --data data --out out [--split 2022-12-31] [--thr 60]

回答三個問題
  Q1 每一個門檻單獨有沒有預測力？   -> IC(分數與未來報酬的等級相關)、五分位報酬
  Q2 六項合起來能不能當買賣依據？   -> 通過數越多，未來超額報酬是否單調上升；多種選股規則的淨報酬
  Q3 結果是真的還是過度配適？       -> 樣本內/樣本外切開看，且逐一拿掉單一門檻看貢獻

交易假設：每月底產生訊號，隔一交易日收盤價成交，持有一個月再換，等權重
         手續費 0.1425% x 買賣各一次 + 證交稅 0.3%(賣出)，不打折，偏保守
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from six_gates import GATE_NAMES, GATES, METRIC_ZH

G = list(GATES)
BUY, SELL = 0.001425, 0.001425 + 0.003
HS = (1, 3, 6, 12)


# ───────────────────────── 未來報酬 ─────────────────────────
def fwd_returns(adj, dates, h):
    idx = adj.index
    res = pd.DataFrame(np.nan, index=pd.DatetimeIndex(dates), columns=adj.columns)
    for i, d in enumerate(dates):
        if i + h >= len(dates):
            continue
        a = idx.searchsorted(d, side="right")
        b = idx.searchsorted(dates[i + h], side="right")
        if a >= len(idx) or b >= len(idx):
            continue
        res.iloc[i] = adj.iloc[b].values / adj.iloc[a].values - 1
    res.index.name, res.columns.name = "date", "stock_id"
    return res


def load(data: Path, out: Path, fix=True):
    P = pd.read_csv(out / "gates_panel.csv", parse_dates=["date"], dtype={"stock_id": str})
    px = pd.read_csv(data / "prices.csv", parse_dates=["date"], dtype={"stock_id": str})
    adj = px.pivot_table(index="date", columns="stock_id", values="adj_close", aggfunc="last").sort_index().ffill(limit=5)
    # 單日漲跌幅超過 25%（台股有 10% 漲跌幅限制）多半是減資、分割等未調整事件，不是真實報酬 -> 當日報酬視為 0
    # 上市前 6 個交易日不限漲跌幅，予以保留
    ret = adj.pct_change(fill_method=None)
    age = adj.notna().cumsum()
    bad = (ret.abs() > 0.25) & (age > 6) if fix else (ret.abs() > 9e9)
    print(f"股價異常跳動 {int(bad.values.sum())} 筆，已當日報酬歸零處理")
    adj = (1 + ret.mask(bad, 0).fillna(0)).cumprod().where(adj.notna())
    dates = sorted(P["date"].unique())
    dates = [pd.Timestamp(d) for d in dates]
    for h in HS:
        s = fwd_returns(adj, dates, h).stack().rename(f"fwd{h}").reset_index()
        P = P.merge(s, on=["date", "stock_id"], how="left")
    P = P[P["composite"].notna()].copy()  # 所有分析共用同一個宇宙
    P["ex3"] = P["fwd3"] - P.groupby("date")["fwd3"].transform("mean")
    P["ex6"] = P["fwd6"] - P.groupby("date")["fwd6"].transform("mean")
    bench = None
    bf = data / "benchmark.csv"
    if bf.exists():
        b = pd.read_csv(bf, parse_dates=["date"])
        b = b[b["ticker"] == "^TWII"].set_index("date")["adj_close"].sort_index()
        bench = fwd_returns(b.to_frame("TWII"), dates, 1)["TWII"]
    P.attrs["adj"] = adj
    return P, bench


# ───────────────────────── IC 與分位 ─────────────────────────
def ic_series(P, g, h):
    col = f"fwd{h}"
    rows = {}
    for d, df in P.dropna(subset=[g, col]).groupby("date"):
        if len(df) >= 20:
            rows[d] = df[g].corr(df[col], method="spearman")
    return pd.Series(rows, dtype=float).dropna()


def ic_table(P, split):
    rows = []
    for g in G:
        for h in HS:
            s = ic_series(P, g, h)
            n = len(s)
            if n < 6:
                continue
            t = s.mean() / s.std() * np.sqrt(n / h) if s.std() > 0 else np.nan  # 重疊報酬 -> 有效樣本 n/h
            rows.append(dict(gate=g, h=h, n=n, ic=s.mean(), t=t, hit=(s > 0).mean(),
                             ic_is=s[s.index <= split].mean(), ic_oos=s[s.index > split].mean()))
    return pd.DataFrame(rows)


def quintiles(P, h=6):
    out = {}
    col = f"fwd{h}"
    for g in G:
        d = P.dropna(subset=[g, col]).copy()
        d["q"] = np.ceil(d.groupby("date")[g].rank(pct=True, method="first") * 5).clip(1, 5)
        m = d.groupby(["date", "q"])[col].mean().unstack().mean()
        out[g] = m
    return pd.DataFrame(out).T


# ───────────────────────── 策略模擬 ─────────────────────────
def run_strategy(groups, pick):
    prev = pd.Series(dtype=float)
    rets, nh = {}, {}
    for d, df in groups.items():
        df = df[df["fwd1"].notna()]
        if df.empty:
            continue
        sel = df[pick(df)]
        if len(sel):
            w = pd.Series(1.0 / len(sel), index=sel["stock_id"].values)
            gross = float(sel["fwd1"].mean())
        else:
            w = pd.Series(dtype=float)
            gross = 0.0
        al = w.index.union(prev.index)
        a, b = w.reindex(al).fillna(0), prev.reindex(al).fillna(0)
        cost = np.clip(a - b, 0, None).sum() * BUY + np.clip(b - a, 0, None).sum() * SELL
        rets[d], nh[d] = gross - cost, len(sel)
        prev = w
    return pd.Series(rets), pd.Series(nh)


def perf(r, bench=None):
    r = r.dropna()
    n = len(r)
    if n < 6:
        return dict(CAGR=np.nan, Vol=np.nan, Sharpe=np.nan, MDD=np.nan, Excess=np.nan, Win=np.nan, N=n)
    cum = (1 + r).cumprod()
    vol = r.std() * np.sqrt(12)
    o = dict(CAGR=cum.iloc[-1] ** (12 / n) - 1, Vol=vol, Sharpe=r.mean() * 12 / vol if vol > 0 else np.nan,
             MDD=(cum / cum.cummax() - 1).min(), N=n)
    if bench is not None:
        ex = (r - bench.reindex(r.index)).dropna()
        o["Excess"], o["Win"] = ex.mean() * 12, (ex > 0).mean()
    else:
        o["Excess"], o["Win"] = np.nan, np.nan
    return o


def strategies(P):
    thr = P.attrs["thr"]
    S = {}
    S["全體等權(基準)"] = lambda d: d["stock_id"].notna()
    S["六門檻全過(g1-3>=50, g4-5均>=50, g6>=50)"] = lambda d: (d.g1 >= 50) & (d.g2 >= 50) & (d.g3 >= 50) & ((d.g4 + d.g5) / 2 >= 50) & (d.g6 >= 50)
    S[f"六項皆>={thr}"] = lambda d: (d[G] >= thr).all(axis=1)
    S[f">=5項過{thr}"] = lambda d: (d[G] >= thr).sum(axis=1) >= 5
    S[f">=4項過{thr}"] = lambda d: (d[G] >= thr).sum(axis=1) >= 4
    S["營運三項>=50 且 估值前40%"] = lambda d: (d.g1 >= 50) & (d.g2 >= 50) & (d.g3 >= 50) & (d.g6 >= 60)
    S["綜合分前20%"] = lambda d: d["composite"] >= d["composite"].quantile(0.8)
    S["綜合分後20%(對照)"] = lambda d: d["composite"] <= d["composite"].quantile(0.2)
    for g in G:
        S[f"單一{GATE_NAMES[g]}前20%"] = (lambda gg: lambda d: d[gg] >= d[gg].quantile(0.8))(g)
    for g in G:
        rest = [x for x in G if x != g]
        S[f"拿掉{GATE_NAMES[g]}後綜合前20%"] = (lambda rr: lambda d: (lambda c: c >= c.quantile(0.8))(d[rr].mean(axis=1)))(rest)
    return S


# ───────────────────────── 評星 ─────────────────────────
def stars_for(row, spread=None):
    """依 6 個月 IC 的顯著性、樣本內外一致性、以及最高分組是否真的勝過最低分組，評 1~5 星。"""
    if row is None or row["n"] < 24:
        return 0, "樣本不足"
    if spread is not None and row["ic"] > 0 and spread <= 0:
        return 2, "IC 為正但最高分組反而輸最低分組（關係不穩）"
    same = row["ic_is"] > 0 and row["ic_oos"] > 0
    if row["t"] >= 2 and same:
        return 5, "預測力顯著，且樣本內外一致"
    if row["t"] >= 1.5 and same:
        return 4, "預測力偏強，樣本內外一致"
    if row["ic"] > 0 and same:
        return 3, "方向正確但統計上不顯著"
    if row["ic"] > 0:
        return 2, "整體為正，但樣本內外不一致"
    return 1, "無預測力或方向相反"


TIER = {5: "g", 4: "g", 3: "y", 2: "r", 1: "r", 0: "r"}


# ───────────────────────── HTML ─────────────────────────
CSS = """
body{background:#FCF8F0;color:#2b2a27;font-family:-apple-system,'Noto Sans TC','Microsoft JhengHei',sans-serif;margin:0;padding:28px;line-height:1.55}
.wrap{max-width:1180px;margin:0 auto}h1{font-size:26px;margin:0 0 4px}h2{font-size:19px;margin:34px 0 10px;border-left:5px solid #c9a96b;padding-left:10px}
.sub{color:#7a7467;font-size:13px}.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}
.card{background:#fffdf8;border:1px solid #e8dfcb;border-radius:12px;padding:14px 16px}
.card h3{margin:0 0 4px;font-size:16px}.stars{font-size:19px;letter-spacing:2px}
.g{border-top:5px solid #2e7d32}.y{border-top:5px solid #c58b0a}.r{border-top:5px solid #b03a2e}
.tag{display:inline-block;font-size:12px;padding:1px 8px;border-radius:10px}.tg{background:#e6f2e3;color:#2e7d32}.ty{background:#fbf1d9;color:#9a6b05}.tr{background:#f8e1dd;color:#b03a2e}
table{border-collapse:collapse;width:100%;background:#fffdf8;font-size:13px}th,td{border-bottom:1px solid #eee4cf;padding:6px 8px;text-align:right}th{background:#f4ecda;text-align:right}
td:first-child,th:first-child{text-align:left}.note{font-size:12.5px;color:#6b6558}.pos{color:#2e7d32}.neg{color:#b03a2e}
.verdict{background:#fffdf8;border:1px solid #e8dfcb;border-left:6px solid #c9a96b;border-radius:10px;padding:14px 18px}
ul{margin:6px 0 6px 18px;padding:0}small{color:#7a7467}
"""


def fp(x, d=1):
    return "–" if pd.isna(x) else f"{x*100:.{d}f}%"


def cls(x):
    return "" if pd.isna(x) else ("pos" if x > 0 else "neg")


def svg_lines(series, w=1100, h=340):
    series = {k: v.dropna() for k, v in series.items() if len(v.dropna()) > 1}
    allv = pd.concat(series.values())
    lo, hi = np.log(allv.min()) - 0.05, np.log(allv.max()) + 0.05
    t0 = min(s.index.min() for s in series.values())
    t1 = max(s.index.max() for s in series.values())
    L, R, T, B = 48, 12, 12, 26

    def X(t):
        return L + (t - t0).days / max((t1 - t0).days, 1) * (w - L - R)

    def Y(v):
        return T + (1 - (np.log(v) - lo) / (hi - lo)) * (h - T - B)

    pal = ["#8c8c8c", "#c0392b", "#2e7d32", "#1f5fa8", "#b9770e", "#7d3c98"]
    o = [f'<svg viewBox="0 0 {w} {h}" width="100%" style="background:#fffdf8;border:1px solid #e8dfcb;border-radius:10px">']
    for tick in [0.5, 1, 2, 4, 8, 16, 32]:
        if lo <= np.log(tick) <= hi:
            y = Y(tick)
            o.append(f'<line x1="{L}" x2="{w-R}" y1="{y:.1f}" y2="{y:.1f}" stroke="#eee4cf"/><text x="4" y="{y+4:.1f}" font-size="11" fill="#7a7467">{tick}x</text>')
    for yr in range(t0.year + 1, t1.year + 1):
        x = X(pd.Timestamp(yr, 1, 1))
        o.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{T}" y2="{h-B}" stroke="#f1e9d6"/><text x="{x-14:.1f}" y="{h-8}" font-size="11" fill="#7a7467">{yr}</text>')
    for i, (k, s) in enumerate(series.items()):
        pts = " ".join(f"{X(t):.1f},{Y(v):.1f}" for t, v in s.items())
        o.append(f'<polyline fill="none" stroke="{pal[i % len(pal)]}" stroke-width="{2.4 if i else 1.6}" points="{pts}"/>')
    lx = L + 8
    for i, k in enumerate(series):
        o.append(f'<rect x="{lx}" y="{T+4}" width="12" height="4" fill="{pal[i % len(pal)]}"/><text x="{lx+16}" y="{T+10}" font-size="12" fill="#2b2a27">{k}</text>')
        lx += 16 + 12 * len(k) + 24
    o.append("</svg>")
    return "".join(o)


def star_str(n):
    return "★" * n + "☆" * (5 - n) if n else "—"


def score_cell(v):
    if pd.isna(v):
        return "<td>–</td>"
    c = "#e6f2e3" if v >= 70 else "#fbf1d9" if v >= 50 else "#f8e1dd"
    return f'<td style="background:{c}">{v:.0f}</td>'


def build_html(P, ict, quint, perfs, curves, split, thr, out):
    first, last = P["date"].min().date(), P["date"].max().date()
    ic6 = ict[ict.h == 6].set_index("gate") if len(ict) else pd.DataFrame()
    cards, stars = [], {}
    for g in G:
        row = ic6.loc[g] if g in ic6.index else None
        st, why = stars_for(row, (quint.loc[g][5] - quint.loc[g][1]) if row is not None else None)
        stars[g] = st
        t = TIER[st]
        body = ""
        if row is not None:
            q = quint.loc[g]
            body = (f"<div class='sub'>6個月 IC <b class='{cls(row.ic)}'>{row.ic:+.3f}</b>　t≈{row.t:.1f}　IC為正月份 {row.hit:.0%}</div>"
                    f"<div class='sub'>樣本內 {row.ic_is:+.3f}　樣本外 {row.ic_oos:+.3f}</div>"
                    f"<div class='sub'>最高分組 − 最低分組 6個月報酬：<b class='{cls(q[5]-q[1])}'>{fp(q[5]-q[1])}</b></div>")
        metrics = "、".join(METRIC_ZH[m] for m, _ in GATES[g])
        cards.append(f"<div class='card {t}'><h3>{GATE_NAMES[g]}</h3><div class='stars'>{star_str(st)}</div>"
                     f"<span class='tag t{t}'>{why}</span>{body}<div class='note' style='margin-top:6px'>指標：{metrics}</div></div>")

    # 結論
    good = [GATE_NAMES[g] for g in G if stars[g] >= 4]
    mid = [GATE_NAMES[g] for g in G if stars[g] == 3]
    bad = [GATE_NAMES[g] for g in G if stars[g] <= 2]
    key = [k for k in perfs if k.startswith("六門檻全過")][0]
    base = perfs["全體等權(基準)"]
    pk = perfs[key]
    npass = P.dropna(subset=["npass60", "ex6"]).groupby("npass60")["ex6"].mean()
    mono = len(npass) >= 4 and npass.is_monotonic_increasing
    verdict = [
        f"<li>有效門檻（★4 以上）：<b>{'、'.join(good) or '無'}</b>；邊緣（★3）：{'、'.join(mid) or '無'}；站不住腳（★2 以下）：<b>{'、'.join(bad) or '無'}</b></li>",
        f"<li>通過門檻數與未來6個月超額報酬{'呈單調上升（越多項過關越好）' if mono else '沒有單調關係（通過越多項不代表越好）'}</li>",
        f"<li>「六門檻全過」全期年化 {fp(pk['all']['CAGR'])} vs 基準 {fp(base['all']['CAGR'])}；樣本外 {fp(pk['oos']['CAGR'])} vs {fp(base['oos']['CAGR'])}；平均持股 {pk['avg_n']:.1f} 檔、持有比例 {pk['exposure']:.0%}</li>",
    ]

    ictab = "".join(
        f"<tr><td>{GATE_NAMES[r.gate]}</td><td>{r.h}</td><td class='{cls(r.ic)}'>{r.ic:+.3f}</td><td>{r.t:.1f}</td><td>{r.hit:.0%}</td>"
        f"<td class='{cls(r.ic_is)}'>{r.ic_is:+.3f}</td><td class='{cls(r.ic_oos)}'>{r.ic_oos:+.3f}</td></tr>"
        for r in ict.itertuples()
    )
    qtab = "".join(
        f"<tr><td>{GATE_NAMES[g]}</td>" + "".join(f"<td>{fp(quint.loc[g][k])}</td>" for k in range(1, 6))
        + f"<td class='{cls(quint.loc[g][5]-quint.loc[g][1])}'><b>{fp(quint.loc[g][5]-quint.loc[g][1])}</b></td></tr>"
        for g in G
    )
    pt = P.dropna(subset=["npass60", "fwd6"])
    ptab = ""
    for k, d in pt.groupby("npass60"):
        ptab += (f"<tr><td>{int(k)} 項</td><td>{len(d):,}</td><td class='{cls(d.ex3.mean())}'>{fp(d.ex3.mean())}</td>"
                 f"<td class='{cls(d.ex6.mean())}'>{fp(d.ex6.mean())}</td><td>{(d.fwd6 > 0).mean():.0%}</td></tr>")
    stab = ""
    for k, p in perfs.items():
        stab += (f"<tr><td>{k}</td><td>{fp(p['all']['CAGR'])}</td><td>{p['all']['Sharpe']:.2f}</td><td>{fp(p['all']['MDD'])}</td>"
                 f"<td class='{cls(p['all']['Excess'])}'>{fp(p['all']['Excess'])}</td>"
                 f"<td>{fp(p['is']['CAGR'])}</td><td>{fp(p['oos']['CAGR'])}</td><td class='{cls(p['oos']['Excess'])}'>{fp(p['oos']['Excess'])}</td>"
                 f"<td>{p['avg_n']:.1f}</td><td>{p['exposure']:.0%}</td></tr>")
    last_d = P[P["date"] == P["date"].max()].sort_values("composite", ascending=False).head(25)
    ltab = "".join(
        f"<tr><td>{r.stock_id} {r.name}</td>" + "".join(score_cell(getattr(r, g)) for g in G)
        + f"<td><b>{r.composite:.0f}</b></td><td>{star_str(int(min(5, 1 + r.composite // 20)))}</td></tr>"
        for r in last_d.itertuples()
    )
    ghead = "".join(f"<th>{GATE_NAMES[g]}</th>" for g in G)
    html = f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><title>六門檻回測報告</title><style>{CSS}</style></head><body><div class="wrap">
<h1>六門檻買股法：量化與回測報告</h1>
<div class="sub">資料 {first} ~ {last}　{P['stock_id'].nunique()} 檔半導體相關股　樣本內/外切分：{split.date()}　每月底訊號、等權、已扣手續費與證交稅</div>
<h2>結論</h2><div class="verdict"><ul>{''.join(verdict)}</ul>
<div class="note">★ 評等標準：以 6 個月 IC 檢定，★5 = t≥2 且樣本內外皆為正；★4 = t≥1.5 且一致；★3 = 方向對但不顯著；★2 = 內外不一致，或 IC 為正但最高分組輸最低分組；★1 = 無效或反向。</div></div>
<h2>六門檻逐項體檢</h2><div class="grid">{''.join(cards)}</div>
<h2>統一比較表（最新月底，綜合分前 25 名）</h2>
<table><tr><th>股票</th>{ghead}<th>綜合</th><th>評等</th></tr>{ltab}</table>
<div class="note">每格為 0~100 的「同業內百分位」，≥70 綠、50~70 黃、&lt;50 紅。綜合分為六項平均。</div>
<h2>策略權益曲線（對數座標，起點 = 1）</h2>{svg_lines(curves)}
<h2>策略比較</h2>
<table><tr><th>策略</th><th>年化</th><th>Sharpe</th><th>最大回落</th><th>年化超額</th><th>樣本內年化</th><th>樣本外年化</th><th>樣本外超額</th><th>平均持股</th><th>持有比例</th></tr>{stab}</table>
<div class="note">持有比例 = 有選到股票的月份占比，其餘月份空手（報酬 0）。「拿掉X後」若績效明顯下滑，代表 X 對策略有貢獻。</div>
<h2>通過門檻數 vs 未來超額報酬（門檻 {thr} 分）</h2>
<table><tr><th>通過項數</th><th>觀察數</th><th>3個月超額</th><th>6個月超額</th><th>6個月上漲機率</th></tr>{ptab}</table>
<h2>單一門檻五分位 6 個月報酬</h2>
<table><tr><th>門檻</th><th>Q1(最低)</th><th>Q2</th><th>Q3</th><th>Q4</th><th>Q5(最高)</th><th>Q5−Q1</th></tr>{qtab}</table>
<h2>IC 完整表</h2>
<table><tr><th>門檻</th><th>持有月數</th><th>平均IC</th><th>t(已調重疊)</th><th>IC&gt;0 月份</th><th>樣本內</th><th>樣本外</th></tr>{ictab}</table>
<h2>限制與警語</h2><div class="verdict"><ul>
<li><b>倖存者偏差</b>：股票表是「現在還在」的公司，已下市者不在內，會高估報酬（尤其對低分組是反向、對高分組是順向的偏誤不對稱）。</li>
<li><b>半導體景氣循環</b>：樣本內含 2020–2021 與 2023–2025 的大多頭，單一產業的相關性很高，有效樣本遠少於股票檔數。</li>
<li><b>公告日是假設值</b>：財報用法定期限後一天、月營收用次月 11 日，實際較早公告者被低估，不會產生前視偏差。</li>
<li><b>第 4、5 條是代理指標</b>：ROIC、毛利穩定度、規模空間不等於真正的護城河與 TAM，結果只說明「這組代理指標」有沒有效。</li>
<li>IC 的 t 值已用 n/持有月數 調整重疊，但仍是粗略估計；請以「樣本內外是否一致」為主要判斷。</li></ul></div>
</div></body></html>"""
    (out / "backtest_report.html").write_text(html, encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--out", default="out")
    ap.add_argument("--split", default=None, help="樣本內外切分日，預設為樣本中位日")
    ap.add_argument("--thr", type=float, default=60)
    a = ap.parse_args()
    data, out = Path(a.data), Path(a.out)

    P, bench_idx = load(data, out)
    P.attrs["thr"] = a.thr
    dates = sorted(P["date"].unique())
    split = pd.Timestamp(a.split) if a.split else pd.Timestamp(dates[len(dates) // 2])
    print(f"樣本 {pd.Timestamp(dates[0]).date()} ~ {pd.Timestamp(dates[-1]).date()}，切分 {split.date()}")

    ict = ic_table(P, split)
    quint = quintiles(P, 6)
    groups = {d: df for d, df in P.groupby("date")}
    S = strategies(P)
    base_ret, _ = run_strategy(groups, S["全體等權(基準)"])
    perfs, rets = {}, {}
    for name, fn in S.items():
        r, n = run_strategy(groups, fn)
        rets[name] = r
        perfs[name] = dict(
            all=perf(r, base_ret), is_=None, avg_n=float(n[n > 0].mean()) if (n > 0).any() else 0.0,
            exposure=float((n > 0).mean()), is_dummy=None,
        )
        perfs[name]["is"] = perf(r[r.index <= split], base_ret)
        perfs[name]["oos"] = perf(r[r.index > split], base_ret)

    curves = {"全體等權": (1 + rets["全體等權(基準)"]).cumprod()}
    key = [k for k in S if k.startswith("六門檻全過")][0]
    curves["六門檻全過"] = (1 + rets[key]).cumprod()
    curves["綜合分前20%"] = (1 + rets["綜合分前20%"]).cumprod()
    curves["綜合分後20%"] = (1 + rets["綜合分後20%(對照)"]).cumprod()
    if bench_idx is not None:
        curves["加權指數"] = (1 + bench_idx.reindex(rets["全體等權(基準)"].index).fillna(0)).cumprod()
    for k, v in curves.items():  # 從 1 起算
        curves[k] = pd.concat([pd.Series([1.0], index=[v.index[0] - pd.DateOffset(months=1)]), v])

    out.mkdir(exist_ok=True, parents=True)
    ict.to_csv(out / "ic_table.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame({k: {**{f"{s}_{m}": v for s in ("all", "is", "oos") for m, v in p[s].items()}, "avg_n": p["avg_n"], "exposure": p["exposure"]}
                  for k, p in perfs.items()}).T.to_csv(out / "strategy_summary.csv", encoding="utf-8-sig")
    build_html(P, ict, quint, perfs, curves, split, a.thr, out)
    print("報告：", (out / "backtest_report.html").resolve())
    if len(ict):
        print(ict[ict.h == 6].assign(gate=lambda d: d.gate.map(GATE_NAMES)).round(3).to_string(index=False))


if __name__ == "__main__":
    main()
