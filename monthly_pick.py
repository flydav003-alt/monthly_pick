#!/usr/bin/env python3
"""
每月選股報告（規則 B）：每月 11 日後執行一次

規則 B = 2×營收加速 + 1×現金流 + 1×估值便宜 + 1×價格動能
  - 每個因子先在「同一批股票」中做 0~100 百分位排名，加權平均後取前 3 名
  - 每月用新的前 3 名取代舊持股（回測中最好的做法）
  - 不設停損（回測中任何停損都讓報酬與 Sharpe 變差）

用法：
  python monthly_pick.py --cache cache --out docs --token <FinMind token>
  python monthly_pick.py --cache cache --out docs --no-fetch      # 不更新資料，只用現有快取出報告
"""
import argparse
import html
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import six_gates as sg

WEIGHTS = {"s_yoy_3m": 2, "g3": 1, "g6": 1, "mom": 1}
FACTOR_ZH = {"s_yoy_3m": "營收加速", "g3": "現金流", "g6": "估值便宜", "mom": "價格動能"}
LIQ_MIN_NTD = 30e6  # 近 20 日平均成交值低於 3,000 萬元就標示


# ───────────────────────── 計算 ─────────────────────────
def compute(cache: Path):
    rep = []
    P = sg.build_panel(cache, rep, day=11, append_last=True)
    last = P["date"].max()
    px = pd.read_csv(sg.csvpath(cache, "prices"), parse_dates=["date"], dtype={"stock_id": str})
    px = px.drop_duplicates(["date", "stock_id"], keep="last")
    adj = px.pivot(index="date", columns="stock_id", values="adj_close").sort_index().ffill(limit=5)
    raw = px.pivot(index="date", columns="stock_id", values="close").sort_index().ffill(limit=5)
    # 單日漲跌超過 25%（台股有漲跌幅限制）多半是減資、分割等未調整事件 -> 當日報酬歸零（與回測一致）
    _ret = adj.pct_change(fill_method=None)
    _bad = (_ret.abs() > 0.25) & (adj.notna().cumsum() > 6)
    adj = (1 + _ret.mask(_bad, 0).fillna(0)).cumprod().where(adj.notna())
    vol = px.pivot(index="date", columns="stock_id", values="volume").sort_index()
    e = len(adj) - 1
    mom = adj.iloc[e - 21] / adj.iloc[e - 126] - 1
    val20 = (raw * vol).iloc[-20:].mean()  # 近 20 日平均成交值(元)

    L = P[(P["date"] == last) & P["composite"].notna()].copy()
    L["mom"] = L["stock_id"].map(mom)
    for f in WEIGHTS:
        L["r_" + f] = L[f].rank(pct=True) * 100
    tot = sum(WEIGHTS.values())
    L["score"] = sum(w * L["r_" + f].fillna(0) for f, w in WEIGHTS.items()) / tot
    L["val20"] = L["stock_id"].map(val20)
    L = L.sort_values("score", ascending=False).reset_index(drop=True)
    L["rank"] = np.arange(1, len(L) + 1)
    return P, L, last, px, raw, rep, adj


# ───────────────────────── 小圖 ─────────────────────────
def spark_bars(vals, w=150, h=34):
    v = [x for x in vals if pd.notna(x)]
    if len(v) < 3:
        return ""
    m = max(abs(x) for x in v) or 1
    bw = w / len(vals)
    o = [f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}">']
    z = h / 2
    o.append(f'<line x1="0" x2="{w}" y1="{z}" y2="{z}" stroke="#d9cfb8" stroke-width="1"/>')
    for i, x in enumerate(vals):
        if pd.isna(x):
            continue
        bh = abs(x) / m * (h / 2 - 2)
        y = z - bh if x >= 0 else z
        c = "#c0392b" if x >= 0 else "#2e7d32"  # 台股慣例：紅漲綠跌
        o.append(f'<rect x="{i*bw+1:.1f}" y="{y:.1f}" width="{bw-2:.1f}" height="{max(bh,1):.1f}" fill="{c}"/>')
    o.append("</svg>")
    return "".join(o)


def spark_line(vals, w=150, h=34):
    v = pd.Series(vals).dropna()
    if len(v) < 5:
        return ""
    lo, hi = v.min(), v.max()
    pts = " ".join(f"{i/(len(v)-1)*w:.1f},{h-2-(x-lo)/((hi-lo) or 1)*(h-4):.1f}" for i, x in enumerate(v))
    c = "#c0392b" if v.iloc[-1] >= v.iloc[0] else "#2e7d32"
    return f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}"><polyline fill="none" stroke="{c}" stroke-width="1.8" points="{pts}"/></svg>'


# ───────────────────────── 格式 ─────────────────────────
def pct(x, d=0, sign=False):
    if pd.isna(x):
        return "–"
    return f"{x*100:+.{d}f}%" if sign else f"{x*100:.{d}f}%"


def num(x, d=1):
    return "–" if pd.isna(x) else f"{x:,.{d}f}"


def tier(score):
    if pd.isna(score):
        return "n"
    return "g" if score >= 70 else "y" if score >= 40 else "r"


def stars(score):
    n = 5 if score >= 85 else 4 if score >= 75 else 3 if score >= 65 else 2 if score >= 50 else 1
    return "★" * n + "☆" * (5 - n)


def cell(label, value, sc=None, note=""):
    return (f'<div class="m t{tier(sc)}"><div class="ml">{label}</div><div class="mv">{value}</div>'
            f'{f"<div class=mn>{note}</div>" if note else ""}</div>')


def bar(label, v, w):
    v = 0 if pd.isna(v) else v
    c = {"g": "#4f9a4a", "y": "#d9a21b", "r": "#c0574a"}[tier(v)]
    return (f'<div class="bar"><span class="bl">{label}<small>權重{w}</small></span>'
            f'<span class="bt"><span style="width:{v:.0f}%;background:{c}"></span></span><span class="bv">{v:.0f}</span></div>')


def flags(r, ind_count):
    f = []
    if pd.notna(r.yoy_3m) and r.yoy_3m > 3:
        f.append("近 3 個月營收年增超過 300%，可能是低基期，持續性要再確認")
    if pd.isna(r.pe):
        f.append("近四季獲利為負，無本益比")
    elif r.pe > 60:
        f.append(f"本益比 {r.pe:.0f} 倍偏高")
    if pd.notna(r.pe) and 0 < r.pe < 8:
        f.append(f"本益比僅 {r.pe:.1f} 倍：景氣循環股在獲利高點時本益比最低，回測中「低本益比」並不代表便宜")
    if pd.notna(r.mom) and r.mom > 1.0:
        f.append(f"近 6 個月已上漲 {r.mom*100:.0f}%，追高風險")
    if pd.notna(r.val20) and r.val20 < LIQ_MIN_NTD:
        f.append(f"近 20 日平均成交值僅 {r.val20/1e6:.0f} 百萬元，流動性偏低")
    if ind_count.get(getattr(r, "industry", ""), 0) >= 2 and getattr(r, "industry", ""):
        f.append(f"前 3 名中有 {ind_count[r.industry]} 檔同為「{r.industry}」，分散度不足")
    return f


# ───────────────────────── 歷史換股紀錄 ─────────────────────────
def sim_history(P, adj, last, n_months=25):
    """回測模擬：過去每月 11 日後的訊號日，用同一套規則 B 取前 3 名（未實際購買）。"""
    tot = sum(WEIGHTS.values())
    cur_m = pd.Timestamp(last).to_period("M")
    first = {}
    for d in sorted(P["date"].unique()):
        d = pd.Timestamp(d)
        m = d.to_period("M")
        if m < cur_m and d.day >= 11:
            first.setdefault(m, d)
    idx = adj.index
    out = []
    for m in sorted(first)[-n_months:]:
        d = first[m]
        e = idx.searchsorted(d, side="right") - 1
        if e - 126 < 0:
            continue
        g = P[(P["date"] == d) & P["composite"].notna()].copy()
        g["mom"] = g["stock_id"].map(adj.iloc[e - 21] / adj.iloc[e - 126] - 1)
        for f in WEIGHTS:
            g["r_" + f] = g[f].rank(pct=True) * 100
        g["score"] = sum(w * g["r_" + f].fillna(0) for f, w in WEIGHTS.items()) / tot
        out.append((d, "回測模擬", [(r.stock_id, r.score) for r in g.nlargest(3, "score").itertuples()]))
    return out


def build_periods(sigs, raw, adj):
    """sigs: [(訊號日, 來源, [(代號, 分數)])]，由舊到新。入場=訊號日後第一個交易日收盤，出場=下一次訊號日後第一個交易日收盤。"""
    idx = raw.index
    res = []
    for i, (d, src, picks) in enumerate(sigs):
        a = idx.searchsorted(d, side="right")
        if a >= len(idx):
            continue  # 尚未入場
        if i + 1 < len(sigs):
            b, open_ = idx.searchsorted(sigs[i + 1][0], side="right"), False
        else:
            b, open_ = len(idx) - 1, True
        if b >= len(idx):
            b, open_ = len(idx) - 1, True
        if b <= a and not open_:
            continue
        rows = []
        for sid, sc in picks:
            if sid not in raw.columns:
                continue
            p0, p1 = raw[sid].iloc[a], raw[sid].iloc[b]
            ret = adj[sid].iloc[b] / adj[sid].iloc[a] - 1 if sid in adj.columns else np.nan
            rows.append(dict(sid=sid, score=sc, p0=p0, p1=p1, ret=ret))
        rets = [r["ret"] for r in rows if pd.notna(r["ret"])]
        res.append(dict(sig=d, src=src, a=idx[a], b=idx[b], open=open_, rows=rows, avg=float(np.mean(rets)) if rets else np.nan))
    return res


def render_period(p, names):
    tag = '<span class="tag s-a">實際記錄</span>' if p["src"] == "實際記錄" else '<span class="tag s-b">回測模擬・未購買</span>'
    st = '<span class="tag s-o">持有中，以最新收盤計</span>' if p["open"] else ""
    trs = "".join(
        f'<tr><td class="l">{r["sid"]} {html.escape(str(names.get(r["sid"], "")))}</td><td>{r["score"]:.0f}</td><td>{num(r["p0"],2)}</td><td>{num(r["p1"],2)}</td>'
        f'<td class="{"up" if r["ret"] > 0 else "dn"}"><b>{pct(r["ret"],1,True)}</b></td></tr>'
        for r in p["rows"]
    )
    cls_ = "up" if pd.notna(p["avg"]) and p["avg"] > 0 else "dn"
    return (f'<div class="period"><div class="ph"><span><b>{p["sig"].strftime("%Y-%m-%d")}</b> 訊號 · 入場 {p["a"].strftime("%m/%d")} → {"最新" if p["open"] else "出場"} {p["b"].strftime("%m/%d")}</span>'
            f'<span>{tag}{st}<span class="pr {cls_}">3檔平均 {pct(p["avg"],1,True)}</span></span></div>'
            f'<table><tr><th class="l">股票</th><th>分數</th><th>入場價</th><th>{"最新價" if p["open"] else "出場價"}</th><th>報酬</th></tr>{trs}</table></div>')


def render_history(periods, names, keep=3):
    if not periods:
        return '<div class="box">尚無足夠歷史可顯示。</div>'
    ps = sorted(periods, key=lambda p: p["sig"], reverse=True)
    closed = [p for p in ps if not p["open"] and pd.notna(p["avg"])]

    def stats(lst):
        if not lst:
            return "–", "–", "–"
        a = np.array([p["avg"] for p in lst])
        return pct(a.mean(), 1, True), f"{(a > 0).mean():.0%}", pct(np.prod(1 + a) - 1, 0, True)

    s3, s24 = stats(closed[:3]), stats(closed)
    n_act = sum(1 for p in closed if p["src"] == "實際記錄")
    head = (f'<div class="picks" style="grid-template-columns:repeat(3,1fr);margin-bottom:14px">'
            f'<div class="card"><div class="cd">近 3 期（已結束）</div><div class="sc" style="font-size:26px">{s3[0]}</div><div class="cd">平均每期 · 勝率 {s3[1]} · 累積 {s3[2]}</div></div>'
            f'<div class="card"><div class="cd">近 {len(closed)} 期（約 {len(closed)/12:.1f} 年）</div><div class="sc" style="font-size:26px">{s24[0]}</div><div class="cd">平均每期 · 勝率 {s24[1]} · 累積 {s24[2]}</div></div>'
            f'<div class="card"><div class="cd">資料來源</div><div class="sc" style="font-size:26px">{n_act} / {len(closed)-n_act}</div><div class="cd">實際記錄期數 / 回測模擬期數</div></div></div>')
    top = "".join(render_period(p, names) for p in ps[:keep])
    rest = ps[keep:]
    fold = (f'<details class="fold"><summary>展開更早的 {len(rest)} 期（回測模擬為主）</summary>' + "".join(render_period(p, names) for p in rest) + "</details>") if rest else ""
    note = ('<div class="sub" style="margin-top:8px">報酬為「入場日收盤 → 出場日收盤」，採還原權息價計算（含股利）、<b>未扣手續費與證交稅</b>（回測中每月約吃掉 1% 左右）；入場價與出場價為當日實際收盤價，除權息時兩者算出的漲跌可能略有差異。'
            '「回測模擬」是用同一套規則、當時已知的資料回推的名單，<b>你並沒有買</b>；它屬於事後可重現的紀錄，不能和實際成交混為一談。</div>')
    return head + top + fold + note


CSS = """
*{box-sizing:border-box}body{background:#FCF8F0;color:#2b2a27;margin:0;padding:30px 18px 60px;font-family:-apple-system,'Noto Sans TC','Microsoft JhengHei',sans-serif;line-height:1.55}
.wrap{max-width:1120px;margin:0 auto}h1{font-size:28px;margin:0}h2{font-size:19px;margin:38px 0 12px;border-left:5px solid #c9a96b;padding-left:10px}
.sub{color:#7a7467;font-size:13px}.hdr{display:flex;justify-content:space-between;align-items:flex-end;flex-wrap:wrap;gap:8px}
.pill{display:inline-block;background:#f4ecda;border:1px solid #e3d6b8;border-radius:20px;padding:3px 12px;font-size:12.5px;color:#6b5a30;margin-right:6px}
.picks{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}
.card{background:#fffdf8;border:1px solid #e8dfcb;border-radius:14px;padding:16px 18px;box-shadow:0 1px 3px rgba(120,100,50,.08)}
.card.top{border-top:6px solid #c9a96b}.rk{font-size:12px;color:#9a7f3d;font-weight:700;letter-spacing:1px}
.nm{font-size:22px;font-weight:700;margin:2px 0}.cd{color:#7a7467;font-size:13px}.sc{font-size:34px;font-weight:800;color:#8a6d1f;line-height:1}
.st{font-size:18px;color:#c9a96b;letter-spacing:2px}.px{font-size:15px;margin-top:4px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:7px;margin:12px 0}
.m{border-radius:8px;padding:6px 8px;background:#f7f1e3}.tg{background:#e6f2e3}.ty{background:#fbf1d9}.tr{background:#f8e1dd}.tn{background:#f1ede3}
.ml{font-size:11.5px;color:#6b6558}.mv{font-size:16px;font-weight:700}.mn{font-size:11px;color:#7a7467}
.bar{display:flex;align-items:center;gap:8px;font-size:12.5px;margin:3px 0}.bl{width:98px}.bl small{color:#9a9384;margin-left:3px;font-size:10.5px}
.bt{flex:1;height:9px;background:#efe7d3;border-radius:5px;overflow:hidden}.bt span{display:block;height:100%}.bv{width:26px;text-align:right;font-weight:700}
.warn{background:#fdf0e4;border:1px solid #efd2b0;color:#8a4b14;border-radius:8px;padding:6px 10px;font-size:12.5px;margin-top:6px}
.sp{display:flex;gap:14px;margin-top:8px;font-size:11.5px;color:#7a7467}.sp div{flex:1}
table{border-collapse:collapse;width:100%;background:#fffdf8;font-size:13px;border:1px solid #e8dfcb;border-radius:10px;overflow:hidden}
th,td{padding:7px 9px;border-bottom:1px solid #f0e7d2;text-align:right;white-space:nowrap}th{background:#f4ecda;color:#5b4d2b}
td:first-child,th:first-child,td.l,th.l{text-align:left}.buy{color:#b03a2e;font-weight:700}.sell{color:#2e7d32;font-weight:700}.hold{color:#8a6d1f;font-weight:700}
.up{color:#c0392b}.dn{color:#2e7d32}.c-g{background:#e6f2e3}.c-y{background:#fbf1d9}.c-r{background:#f8e1dd}
.box{background:#fffdf8;border:1px solid #e8dfcb;border-left:6px solid #c9a96b;border-radius:10px;padding:14px 18px;font-size:13.5px}
.box ul{margin:6px 0 0 18px;padding:0}.foot{font-size:12px;color:#8a8473;margin-top:34px}
.period{background:#fffdf8;border:1px solid #e8dfcb;border-radius:12px;padding:10px 14px;margin:10px 0}.ph{display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;font-size:13.5px;margin-bottom:6px}
.pr{font-weight:800;font-size:15px;margin-left:8px}.tag{display:inline-block;font-size:11.5px;border-radius:10px;padding:1px 9px;margin-left:6px}.s-a{background:#f3e3b8;color:#6b4e0a}.s-b{background:#ebe7dd;color:#6b6558}.s-o{background:#e3eef8;color:#1f5fa8}
details.fold{margin-top:10px}details.fold summary{cursor:pointer;color:#8a6d1f;font-weight:700;padding:8px 2px}
@media(max-width:900px){.picks{grid-template-columns:1fr}}
"""


def pick_card(r, rev_yoy, price_series, ind_count, role="買進"):
    fl = flags(r, ind_count)
    bars = "".join(bar(FACTOR_ZH[f], getattr(r, "r_" + f), w) for f, w in WEIGHTS.items())
    grid = "".join([
        cell("近3月營收年增", pct(r.yoy_3m, 0, True), r.s_yoy_3m),
        cell("近12月營收年增", pct(r.yoy_12m, 0, True), r.s_yoy_12m),
        cell("年增為正月數", pct(r.pos12, 0), r.s_pos12, "近12個月"),
        cell("毛利率", pct(r.gm_ttm, 1), r.s_gm_ttm, f"年變動 {r.gm_chg*100:+.1f}pt" if pd.notna(r.gm_chg) else ""),
        cell("營業利益率", pct(r.om_ttm, 1), r.s_om_ttm),
        cell("營業現金流/淨利", num(r.cfo_ni, 2) + "x", r.s_cfo_ni),
        cell("自由現金流率", pct(r.fcf_margin, 1), r.s_fcf_margin),
        cell("本益比", num(r.pe, 1) + "x" if pd.notna(r.pe) else "虧損", r.s_ey, f"自身3年分位 {r.pe_pct_own*100:.0f}%" if pd.notna(r.pe_pct_own) and pd.notna(r.pe) else ""),
        cell("近6月漲幅(動能)", pct(r.mom, 0, True), r.r_mom),
        cell("ROIC(近似)", pct(r.roic, 1), r.s_roic),
        cell("ROE", pct(r.roe, 1), r.s_roe),
        cell("營收3年CAGR", pct(r.rev_cagr3, 0, True), r.s_rev_cagr3),
    ])
    ind = f" · {html.escape(str(r.industry))}" if getattr(r, "industry", "") else ""
    return f"""<div class="card top"><div class="rk">第 {int(r.rank)} 名 · {role}</div>
<div class="nm">{html.escape(str(r.name))}</div><div class="cd">{r.stock_id}{ind}</div>
<div style="display:flex;justify-content:space-between;align-items:flex-end;margin-top:8px"><div><div class="sc">{r.score:.0f}</div><div class="cd">綜合分(0-100)</div></div>
<div style="text-align:right"><div class="st">{stars(r.score)}</div><div class="px">收盤 <b>{r.close:,.1f}</b></div><div class="cd">近20日均成交值 {num(r.val20/1e6,0)} 百萬</div></div></div>
<div style="margin-top:10px">{bars}</div><div class="grid">{grid}</div>
<div class="sp"><div>近12個月營收年增<br>{spark_bars(rev_yoy)}</div><div>近6個月股價<br>{spark_line(price_series)}</div></div>
{''.join(f'<div class="warn">⚠ {x}</div>' for x in fl)}</div>"""


def build_html(L, last, prev, perf_prev, rep_notes, universe_n, fresh, hist_html="", prev_src="實際記錄"):
    top3, nxt = L.head(3), L.iloc[3:10]
    ind_count = top3["industry"].value_counts().to_dict() if "industry" in L.columns else {}
    cards = "".join(pick_card(r, r.rev_yoy_series, r.px_series, ind_count) for r in top3.itertuples())

    # 換股指令
    cur = list(top3["stock_id"])
    rows = ""
    def info(sid):
        return perf_prev.get(sid, {})
    def money(x):
        return "–" if pd.isna(x) else f"{x:,.2f}"
    if prev is not None:
        prev_ids = list(prev["stock_id"])
        for sid in prev_ids:
            if sid not in cur:
                pr = info(sid)
                rows += (f'<tr><td class="l sell">賣出</td><td class="l">{sid} {html.escape(str(pr.get("name","")))}</td><td>{pr.get("entry_date","–")}</td><td>{money(pr.get("entry_px"))}</td>'
                         f'<td>{money(pr.get("now_px"))}<br><small>{pr.get("now_date","")}</small></td><td class="{"up" if (pr.get("ret") or 0) > 0 else "dn"}"><b>{pct(pr.get("ret"),1,True)}</b></td><td class="l">不在本月前 3 名，下一個交易日賣出</td></tr>')
        for r in top3.itertuples():
            if r.stock_id in prev_ids:
                pr = info(r.stock_id)
                rows += (f'<tr><td class="l hold">續抱</td><td class="l">{r.stock_id} {html.escape(str(r.name))}</td><td>{pr.get("entry_date","–")}</td><td>{money(pr.get("entry_px"))}</td>'
                         f'<td>{money(pr.get("now_px"))}<br><small>{pr.get("now_date","")}</small></td><td class="{"up" if (pr.get("ret") or 0) > 0 else "dn"}"><b>{pct(pr.get("ret"),1,True)}</b></td><td class="l">仍在前 3 名（分數 {r.score:.0f}）</td></tr>')
            else:
                rows += f'<tr><td class="l buy">買進</td><td class="l">{r.stock_id} {html.escape(str(r.name))}</td><td>下一個交易日</td><td>–</td><td>–</td><td>–</td><td class="l">新進前 3 名，分數 {r.score:.0f}</td></tr>'
        src_note = ("上期持股為你的<b>實際記錄</b>" if prev_src == "實際記錄" else "你尚無實際記錄，上期持股是<b>回測模擬</b>（假設你上月已依策略買進）")
        note = f"{src_note}；上次訊號日 {prev['date'].iloc[0]}。報酬 = 入場日收盤 → 最新收盤，未含股利與交易成本"
    else:
        for r in top3.itertuples():
            rows += f'<tr><td class="l buy">買進</td><td class="l">{r.stock_id} {html.escape(str(r.name))}</td><td>下一個交易日</td><td>–</td><td>–</td><td>–</td><td class="l">首次執行，分數 {r.score:.0f}</td></tr>'
        note = "尚無上期紀錄"
    order = (f'<table><tr><th class="l">動作</th><th class="l">股票</th><th>入場日</th><th>入場價</th><th>最新價</th><th>持有報酬</th><th class="l">原因</th></tr>{rows}</table>'
             f'<div class="sub" style="margin-top:6px">{note}。操作時點：本報告出爐後的下一個交易日，三檔等權重（各 1/3）。更早的紀錄見下方「歷史換股紀錄」。</div>')

    # 前 10 名表
    def c(v, sc):
        return f'class="c-{tier(sc)}"' if pd.notna(sc) else ""
    trs = ""
    for r in L.head(10).itertuples():
        trs += (f'<tr><td class="l"><b>{int(r.rank)}</b> {r.stock_id} {html.escape(str(r.name))}</td><td><b>{r.score:.0f}</b></td><td>{stars(r.score)}</td>'
                f'<td {c(0,r.r_s_yoy_3m)}>{r.r_s_yoy_3m:.0f}</td><td {c(0,r.r_g3)}>{r.r_g3:.0f}</td><td {c(0,r.r_g6)}>{r.r_g6:.0f}</td><td {c(0,r.r_mom)}>{r.r_mom if pd.notna(r.r_mom) else 0:.0f}</td>'
                f'<td>{pct(r.yoy_3m,0,True)}</td><td>{pct(r.gm_ttm,1)}</td><td>{num(r.cfo_ni,2)}x</td><td>{num(r.pe,1) if pd.notna(r.pe) else "虧損"}</td><td>{pct(r.mom,0,True)}</td><td>{r.close:,.1f}</td><td>{num(r.val20/1e6,0)}</td></tr>')
    table10 = ('<table><tr><th class="l">股票</th><th>綜合分</th><th>評等</th><th>營收加速<br><small>權重2</small></th><th>現金流</th><th>估值便宜</th><th>動能</th>'
               '<th>近3月營收年增</th><th>毛利率</th><th>現金流/淨利</th><th>本益比</th><th>6月漲幅</th><th>收盤</th><th>20日均值(百萬)</th></tr>' + trs + '</table>'
               '<div class="sub" style="margin-top:6px">第 4~10 名可作為備選：若前 3 名中有流動性不足或不想持有的標的，可由備選遞補（回測只驗證過嚴格取前 3 名）。</div>')

    ym = pd.Timestamp(last).strftime("%Y年%m月")
    html_ = f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>每月選股報告 {ym}</title><style>{CSS}</style></head><body><div class="wrap">
<div class="hdr"><div><h1>每月選股報告 · {ym}</h1>
<div class="sub">訊號日 {pd.Timestamp(last).date()} 收盤 ｜ 股票池 {universe_n} 檔 ｜ 規則 B：2×營收加速 + 現金流 + 估值便宜 + 動能</div></div>
<div><span class="pill">每月 11 日後執行</span>{"<span class=pill style=background:#fdf0e4;color:#8a4b14>預覽：訊號日早於11日</span>" if pd.Timestamp(last).day < 11 else ""}<span class="pill">最多持有 3 檔等權</span><span class="pill">不設停損</span></div></div>

<h2>本月該買什麼</h2><div class="picks">{cards}</div>
<h2>換股指令</h2>{order}
<h2>前 10 名候選與關鍵數據</h2>{table10}

<h2>歷史換股紀錄</h2>{hist_html}

<h2>這份報告怎麼讀</h2><div class="box"><ul>
<li><b>綜合分</b>：四個因子各自在股票池中排 0~100 百分位，營收加速算 2 份，其餘各 1 份，加權平均。分數是相對排名，不是目標價。</li>
<li><b>顏色</b>：綠 ≥70、黃 40~70、紅 &lt;40（相對同股票池的位置）。台股慣例，紅色柱＝營收年增為正、綠色柱＝為負。</li>
<li><b>資料時點</b>：{fresh}</li>
<li><b>為什麼每月只做一次</b>：營收每月 10 日前才公布，財報每季才更新；回測中持有越久報酬越低，且沒有測過每週或每日換股的優勢，頻繁換股只會增加手續費與證交稅。</li>
</ul></div>

<h2>回測摘要與限制（務必閱讀）</h2><div class="box"><ul>
<li>2014–2026 回測，每月 11 日後訊號、等權 3 檔、扣手續費與證交稅：年化約 65%、最大回落約 −70%、單月最差約 −24%。全體等權同期約 19–23%。</li>
<li><b>65% 不能當成預期</b>：此規則是從 2,186 種搭配中事後挑出的最佳組合；以前半段挑選、後半段驗證，只剩約 28%。<b>合理期望約 25%~35%，且仍可能出現 50% 以上的回落</b>。</li>
<li>停損、停利（−5% 到 −30%、+15% 到 +50%）都讓報酬與 Sharpe 變差，因此規則不設停損，也無法保護你免於大回落；若無法承受，請降低投入資金比例。</li>
<li>股票池是你挑選的相對強勢股，帶有「事後挑強者」的偏差，會讓回測偏樂觀；另有倖存者偏差（已下市者不在內）。</li>
<li>只持有 3 檔，單一股票或單一題材（例如記憶體、航運）可以主導績效，請留意上方的集中度與流動性警示。</li></ul></div>
<div class="foot">本報告為歷史統計與機械式排名，不是投資建議，不保證未來報酬。資料來源：FinMind、Yahoo Finance；財報以法定公告期限後才視為已知，月營收次月 11 日後視為已知。</div>
</div></body></html>"""
    return html_


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default="cache")
    ap.add_argument("--out", default="docs")
    ap.add_argument("--token", default="")
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--force", action="store_true", help="本月已出過報告也重做")
    a = ap.parse_args()
    cache, out = Path(a.cache), Path(a.out)
    (out / "history").mkdir(parents=True, exist_ok=True)

    today = pd.Timestamp.now(tz="Asia/Taipei")
    ym = today.strftime("%Y-%m")
    if not a.force and not a.no_fetch and (out / "history" / f"{ym}.html").exists():
        print(f"{ym} 的報告已存在，略過（要重做請加 --force）")
        return 0
    if not a.no_fetch:
        import update_data

        update_data.update_all(cache, a.token)

    P, L, last, px, raw, rep, adj = compute(cache)
    u = pd.read_csv(sg.csvpath(cache, "universe"), dtype={"stock_id": str}).set_index("stock_id")
    L["industry"] = L["stock_id"].map(u["industry"]).fillna("") if "industry" in u.columns else ""
    L["name"] = L["stock_id"].map(u["name"]).fillna(L.get("name"))

    rv = pd.read_csv(sg.csvpath(cache, "month_revenue"), dtype={"stock_id": str})
    ys, ps = {}, {}
    for r in L.head(10).itertuples():
        g = rv[rv["stock_id"] == r.stock_id].sort_values(["revenue_year", "revenue_month"]).set_index(["revenue_year", "revenue_month"])["revenue"]
        y = (g / g.shift(12) - 1).tail(12).tolist()
        ys[r.stock_id] = y
        ps[r.stock_id] = raw[r.stock_id].dropna().tail(126).tolist() if r.stock_id in raw.columns else []
    L["rev_yoy_series"] = L["stock_id"].map(ys)
    L["px_series"] = L["stock_id"].map(ps)

    names = u["name"].to_dict()
    hist_f = out / "picks_history.csv"
    lp0 = pd.Timestamp(last)
    act = []
    if hist_f.exists():
        h = pd.read_csv(hist_f, dtype={"stock_id": str})
        for d, g in h.groupby("date"):
            act.append((pd.Timestamp(d), "實際記錄", [(r.stock_id, r.score) for r in g.sort_values("rank").itertuples()]))
    act = [x for x in act if x[0] < lp0]  # 本期訊號不算「上期」
    first_act = min([x[0] for x in act], default=None)
    sim = [x for x in sim_history(P, adj, last) if first_act is None or x[0] < first_act]
    sigs = sorted(sim + act, key=lambda x: x[0])

    prev, perf_prev, prev_src = None, {}, "回測模擬"
    if sigs:
        d0, prev_src, picks0 = sigs[-1]
        prev = pd.DataFrame({"date": [str(d0.date())] * len(picks0), "stock_id": [p[0] for p in picks0], "name": [names.get(p[0], "") for p in picks0]})
        a0 = raw.index.searchsorted(d0, side="right")
        for sid, _ in picks0:
            if sid in raw.columns and a0 < len(raw):
                perf_prev[sid] = dict(name=names.get(sid, ""), ret=adj[sid].iloc[-1] / adj[sid].iloc[a0] - 1,
                                      entry_date=raw.index[a0].strftime("%m/%d"), entry_px=raw[sid].iloc[a0],
                                      now_px=raw[sid].iloc[-1], now_date=raw.index[-1].strftime("%m/%d"))
    hist_html = render_history(build_periods(sigs, raw, adj), names)

    from update_data import expected_quarter

    lp = pd.Timestamp(last)
    rev_m = (lp - pd.Timedelta(days=10)).to_period("M") - 1  # 次月 11 日起才視為已知
    eq = pd.Timestamp(expected_quarter(lp))
    fresh = (f"月營收至 {rev_m.year}年{rev_m.month}月；財報採用 {eq.year}年Q{(eq.month-1)//3+1}"
             f"（法定期限後才視為已知）；股價至 {lp.date()}")
    if lp.day < 11:
        fresh += "。<b>注意：訊號日早於 11 日，本期部分公司月營收尚未公布，這是預覽版</b>"
    page = build_html(L, last, prev, perf_prev, rep, len(L), fresh, hist_html, prev_src)
    (out / "index.html").write_text(page, encoding="utf-8")
    ymk = pd.Timestamp(last).strftime("%Y-%m")
    is_preview = pd.Timestamp(last).day < 11  # 預覽版只更新首頁，不寫入歷史，也不佔用當月名額
    if not is_preview:
        (out / "history" / f"{ymk}.html").write_text(page, encoding="utf-8")

    new = L.head(3)[["stock_id", "name", "close", "score"]].copy()
    new.insert(0, "rank", [1, 2, 3])
    new.insert(0, "date", str(pd.Timestamp(last).date()))
    old = pd.read_csv(hist_f, dtype={"stock_id": str}) if hist_f.exists() else pd.DataFrame()
    old = old[old["date"] != str(pd.Timestamp(last).date())] if len(old) else old
    if not is_preview:
        pd.concat([old, new], ignore_index=True).to_csv(hist_f, index=False, encoding="utf-8-sig")
    L.drop(columns=["rev_yoy_series", "px_series"]).head(30)[["rank", "stock_id", "name", "score", "close", "yoy_3m", "gm_ttm", "cfo_ni", "pe", "mom", "val20"]].to_csv(out / "latest_top30.csv", index=False, encoding="utf-8-sig")
    print(f"完成：{out/'index.html'}")
    print(L.head(10)[["rank", "stock_id", "name", "score", "close"]].round(1).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
