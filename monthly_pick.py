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
import json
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
import extras as ex
import fx
import swap_rule as sw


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


FACTOR_CSS = {"s_yoy_3m": "rev", "g3": "cfo", "g6": "val", "mom": "mom"}


def factor_share(key):
    return f"{WEIGHTS[key] / sum(WEIGHTS.values()):.0%}"


def bar(label, v, w):
    v = 0 if pd.isna(v) else v
    c = {"g": "#4f9a4a", "y": "#d9a21b", "r": "#c0574a"}[tier(v)]
    key = next(k for k, z in FACTOR_ZH.items() if z == label)
    return (f'<div class="bar"><span class="bl"><i class="sq f-{FACTOR_CSS[key]}"></i>{label}<small>{factor_share(key)}</small></span>'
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
    g = getattr(r, "group", "") or ""
    if g and ind_count.get(g, 0) >= 2:
        f.append(f"持股中有 {ind_count[g]} 檔同為「{g}」，分散度不足（族群景氣高度連動）")
    elif ind_count.get(getattr(r, "industry", ""), 0) >= 2 and getattr(r, "industry", "") and not g:
        f.append(f"持股中有 {ind_count[r.industry]} 檔同為「{r.industry}」，分散度不足")
    return f


# ───────────────────────── 歷史換股紀錄 ─────────────────────────
SCORE_START, SCORE_END = "<!--SCORE-->", "<!--/SCORE-->"
SCORE_COLS = [("score", "綜合分"), ("rev", "營收加速"), ("cfo", "現金流"), ("val", "估值便宜"), ("mom", "價格動能")]
SCORE_WATCH = {"val": sw.VAL_DROP, "mom": sw.MOM_DROP}  # 比進場掉到這個分數就換股


def score_row(g, d, sid):
    r = g[g["stock_id"] == sid]
    if r.empty:
        return None
    r = r.iloc[0]
    out = dict(date=str(pd.Timestamp(d).date()), stock_id=sid, score=r["score"])
    out.update({k: r["r_" + f] for k, f in zip(("rev", "cfo", "val", "mom"), ("s_yoy_3m", "g3", "g6", "mom"))})
    return out


def score_track(out: Path, L, last, names, off):
    """off = swap_rule.official(h)。記錄目前持股每次執行的四因子分數，並與各股的進場分數比較（換股依據）。"""
    if off is None:
        return ""
    last = pd.Timestamp(last)
    _, _, h, sold = off
    lf = out / "score_log.csv"
    log = pd.read_csv(lf, dtype={"stock_id": str}) if lf.exists() else pd.DataFrame(columns=["date", "stock_id"] + [k for k, _ in SCORE_COLS])
    new = [score_row(L, last, s) for s in h["stock_id"]]
    new = [x for x in new if x]
    if new:
        log = pd.concat([log, pd.DataFrame(new)], ignore_index=True) if len(log) else pd.DataFrame(new)
        log = log.drop_duplicates(["date", "stock_id"], keep="last").sort_values(["date", "stock_id"]).round(2)
        log.to_csv(lf, index=False, encoding="utf-8-sig")

    def diff(a, b, label):
        if pd.isna(a) or pd.isna(b):
            return ""
        v = round(a) - round(b)
        c = "up" if v > 0 else "dn" if v < 0 else ""
        return f'<br><small>{label} <span class="{c}">{v:+.0f}</span></small>' if v else f'<br><small>{label} 持平</small>'

    rows = []
    for r in h.itertuples():
        s, since = r.stock_id, str(r.since)
        g = log[(log["stock_id"] == s) & (log["date"] >= since) & (log["date"] <= str(last.date()))].sort_values("date")
        if g.empty:
            continue
        cur = g.iloc[-1]
        prev = g.iloc[-2] if len(g) > 1 else None
        first = g.iloc[0] if g.iloc[0]["date"] == since else None
        base = {"mom": r.mom0, "val": r.val0}
        if first is not None:
            base.update({k: first[k] for k in ("score", "rev", "cfo")})
        tds = []
        for k, zh in SCORE_COLS:
            t = f"<b>{cur[k]:.0f}</b>"
            bad = False
            if k in base and str(last.date()) != since:
                t += diff(cur[k], base[k], "比進場")
            if k in SCORE_WATCH and pd.notna(base.get(k)):
                line = base[k] - SCORE_WATCH[k]
                bad = cur[k] <= line
                t += f'<br><small style="color:#8a8473">換股線 ≤{line:.0f}</small>' if line >= 0 else '<br><small style="color:#8a8473">不會觸發</small>'
            if prev is not None and prev["date"] >= since:
                t += diff(cur[k], prev[k], "比前次")
            tds.append(f'<td{" class=c-r" if bad else ""}>{t}</td>')
        rows.append(f'<tr><td>{html.escape(str(names.get(s, s)))}<br><small>{s} · {since[5:].replace("-", "/")} 進場</small></td>{"".join(tds)}</tr>')
    if not rows:
        return ""
    head = "".join(f"<th>{zh}</th>" for _, zh in SCORE_COLS)
    warn = "".join(f'<div class="warn">⚠ 本月已換出 {s} {names.get(s, "")}：{w}</div>' for s, w in sold.items())
    return (f'<h3 class="h3">持股分數追蹤（換股依據）</h3><div class="sub">目前資料日 {last.date()}。分數是股票池內的 0~100 排名，進場分數是各股被選入當天的值。</div>'
            f'<div class="tw"><table><tr><th>股票</th>{head}</tr>{"".join(rows)}</table></div>{warn}'
            f'<div class="sub">{sw.RULE_TEXT} → <b>下一個交易日換股</b>。任一項成立就換，換上當天排名最高且未持有、本期沒被換掉過的股票。</div>')


def sim_history(P, adj, last, n_months=120):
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
    s_ = sw.SWAPS.get(p["sig"])
    tag = ('<span class="tag s-o">換股</span>' if s_ else '<span class="tag s-o">月選股</span>') + tag
    why = f'<div class="sub" style="margin-bottom:6px">{html.escape(sw.swap_line(p["sig"], s_, names).split("：", 1)[1])}{"（事後補記）" if s_["late"] else ""}</div>' if s_ else ""
    trs = "".join(
        f'<tr><td class="l">{r["sid"]} {html.escape(str(names.get(r["sid"], "")))}</td><td>{r["score"]:.0f}</td><td>{num(r["p0"],2)}</td><td>{num(r["p1"],2)}</td>'
        f'<td class="{"up" if r["ret"] > 0 else "dn"}"><b>{pct(r["ret"],1,True)}</b></td></tr>'
        for r in p["rows"]
    )
    cls_ = "up" if pd.notna(p["avg"]) and p["avg"] > 0 else "dn"
    return (f'<div class="period"><div class="ph"><span><b>{p["sig"].strftime("%Y-%m-%d")}</b> 訊號 · 入場 {p["a"].strftime("%m/%d")} → {"最新" if p["open"] else "出場"} {p["b"].strftime("%m/%d")}</span>'
            f'<span>{tag}{st}<span class="pr {cls_}">3檔平均 {pct(p["avg"],1,True)}</span></span></div>{why}'
            f'<div class="tw"><table><tr><th class="l">股票</th><th>分數</th><th>入場價</th><th>{"最新價" if p["open"] else "出場價"}</th><th>報酬</th></tr>{trs}</table></div></div>')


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
    head = (f'<div class="picks stat3" style="grid-template-columns:repeat(3,1fr);margin-bottom:14px">'
            f'<div class="card"><div class="cd">近 3 期（已結束）</div><div class="sc" style="font-size:26px">{s3[0]}</div><div class="cd">平均每期 · 勝率 {s3[1]} · 累積 {s3[2]}</div></div>'
            f'<div class="card"><div class="cd">近 {len(closed)} 期（約 {((closed[0]["b"] - closed[-1]["a"]).days / 365.25) if closed else 0:.1f} 年）</div><div class="sc" style="font-size:26px">{s24[0]}</div><div class="cd">平均每期 · 勝率 {s24[1]} · 累積 {s24[2]}</div></div>'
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
.ft{display:inline-block;color:#fff;border-radius:8px;padding:0 6px;font-size:10.5px;font-weight:700;margin-bottom:2px}
.sq{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:4px}
.f-rev{background:#2f7ea8}.f-cfo{background:#a8781a}.f-val{background:#7a5ba8}.f-mom{background:#b85c38}
.m.s-rev{border-left:4px solid #2f7ea8}.m.s-cfo{border-left:4px solid #a8781a}.m.s-val{border-left:4px solid #7a5ba8}.m.s-mom{border-left:4px solid #b85c38}
.refh{font-size:12px;color:#8a8473;font-weight:700;margin-top:10px}
details.more{margin-top:6px}details.more summary{cursor:pointer;font-size:12.5px;color:#8a6d1f;font-weight:700;padding:5px 0}details.more.w summary{color:#8a4b14}details.more .grid{margin:4px 0}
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
.tw{overflow-x:auto;-webkit-overflow-scrolling:touch;border-radius:10px;margin:0}
.hero{background:#fffdf8;border:1px solid #e8dfcb;border-left:8px solid #c9a96b;border-radius:16px;padding:16px 22px;margin:18px 0 4px;box-shadow:0 1px 4px rgba(120,100,50,.1)}
.hero.green{border-left-color:#2e7d32}.hero.yellow{border-left-color:#d9a21b}.hero.red{border-left-color:#c0392b}
.hk{font-size:12px;color:#9a7f3d;font-weight:700;letter-spacing:1px}.ht{font-size:28px;font-weight:800;margin:2px 0}.hs{font-size:14.5px;color:#4a463c}
.hr{margin-top:8px}.hb{display:inline-block;background:#f4ecda;border:1px solid #e3d6b8;border-radius:20px;padding:2px 12px;font-size:12.5px;margin:0 6px 4px 0;color:#6b5a30}.hb.bad{background:#fdecea;border-color:#f0b9b2;color:#8c2a20}.hb.mid{background:#fdf0e4;border-color:#efd2b0;color:#8a4b14}
ul.arch{list-style:none;margin:0;padding:0}ul.arch li{padding:5px 0;border-bottom:1px dashed #eadfc6}ul.arch a{color:#8a6d1f;text-decoration:none}
.exit{color:#b8541a}.keep{color:#8a6d1f}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px;vertical-align:middle}
.h3{font-size:15px;margin:18px 0 8px;color:#6b5a30}.chg{background:#fdf0e4;border:1px solid #efd2b0;border-left:6px solid #d9a21b;border-radius:10px;padding:9px 14px;font-size:14px;margin-bottom:10px;color:#7a4a10}
.chg.red{border-left-color:#c0392b;background:#fdecea;color:#8c2a20}.chg.green{border-left-color:#2e7d32;background:#eaf5e8;color:#245c27}
html{scroll-behavior:smooth}[id^=s-]{scroll-margin-top:56px}
.nav{position:sticky;top:0;z-index:50;background:rgba(252,248,240,.95);backdrop-filter:blur(6px);margin:10px -4px 0;padding:8px 4px;border-bottom:1px solid #eadfc6;display:flex;gap:6px}
.nav button{flex:1;min-width:0;cursor:pointer;color:#6b5a30;background:#f4ecda;border:1px solid #e3d6b8;border-radius:18px;padding:7px 4px;font-size:14px;font-family:inherit;white-space:nowrap}.nav button.on{background:#c9a96b;border-color:#c9a96b;color:#fff;font-weight:700}
details.sec{margin-top:26px;background:#fffdf8;border:1px solid #e8dfcb;border-radius:12px;padding:2px 16px}details.sec summary{cursor:pointer;font-size:17px;font-weight:700;padding:12px 0;color:#4a463c}details.sec[open] summary{border-bottom:1px solid #f0e7d2;margin-bottom:10px}
@media(max-width:900px){.picks{grid-template-columns:1fr}.picks.stat3{grid-template-columns:1fr !important}}
@media(max-width:700px){
 body{padding:16px 10px 44px}h1{font-size:22px}h2{font-size:17px;margin:28px 0 10px}
 .card{padding:13px 13px}.nm{font-size:20px}.sc{font-size:30px}
 .grid{grid-template-columns:repeat(2,1fr)}
 .pill{margin-bottom:5px}.hdr>div:last-child{max-width:100%}
 table{font-size:12px}th,td{padding:6px 7px}
 .period{padding:9px 10px}.ph{flex-direction:column;gap:3px}.pr{margin-left:0;display:block}
 .bl{width:104px;white-space:nowrap}.sp{flex-direction:column;gap:6px}
 .box{padding:11px 13px;font-size:13px}
 .t10 tr{display:block;background:#fffdf8;border:1px solid #e8dfcb;border-radius:12px;margin:0 0 10px;padding:6px 10px}
 .t10 tr.h{display:none}.t10,.t10 tbody{display:block;border:0;background:none}
 .t10 td{display:flex;justify-content:space-between;align-items:center;gap:10px;border:0;padding:3px 2px;white-space:normal;font-size:13px}
 .t10 td::before{content:attr(data-l);color:#8a8473;font-size:12px}
 .t10 td.l{display:block;font-size:15px;border-bottom:1px solid #f0e7d2;padding:4px 2px 7px;margin-bottom:4px}.t10 td.l::before{content:none}
}
"""



# ───────────────────────── 燈號：股池 / 大盤 120 日線濾網 ─────────────────────────
# 規則（A′＋進場確認）：股池等權指數 > 120 日線，或 加權指數 > 120 日線 → 任一成立就持有；兩者都跌破才空手。
#   出場：兩者都跌破當天收盤就出場（不等確認）。
#   進場：空手後，任一條站回 120 日線（轉黃或綠）要「連續 REG_CONFIRM 個交易日」都成立，第 N 天收盤才回場。
# 回測 2014-09~2026-12（476 檔名單）：年化約 68%、最大回落 -47%（無濾網 64% / -67%）；濾網與名單皆為事後設計，數字偏樂觀。
REG_MA = 120
REG_CONFIRM = 2
REG_START, REG_END = "<!--REGIME-->", "<!--/REGIME-->"


def light_adj(cache: Path):
    """只讀股價，建立與 compute() 相同處理的還原價（每週燈號用，不碰財報）。"""
    px = pd.read_csv(sg.csvpath(cache, "prices"), parse_dates=["date"], dtype={"stock_id": str})
    px = px.drop_duplicates(["date", "stock_id"], keep="last")
    adj = px.pivot(index="date", columns="stock_id", values="adj_close").sort_index().ffill(limit=5)
    raw = px.pivot(index="date", columns="stock_id", values="close").sort_index().ffill(limit=5)
    _ret = adj.pct_change(fill_method=None)
    _bad = (_ret.abs() > 0.25) & (adj.notna().cumsum() > 6)
    return (1 + _ret.mask(_bad, 0).fillna(0)).cumprod().where(adj.notna()), raw


def confirm_hold(raw_on, kin=REG_CONFIRM):
    """raw_on：每天『任一條在 120 日線上』(0/1，NaN=尚無資料)。持有→空手：當天；空手→持有：需連續 kin 天。
    回傳 (hold, pending)；pending＝目前已站回但還在確認的天數（0 表示沒有在等）。"""
    hv, pv = [], []
    cur, cnt = None, 0
    for v in raw_on.values:
        if pd.isna(v):
            hv.append(np.nan); pv.append(0); continue
        v = int(v)
        if cur is None:
            cur = v
        elif cur == 1 and v == 0:
            cur, cnt = 0, 0
        elif cur == 0 and v == 1:
            cnt += 1
            if cnt >= kin:
                cur, cnt = 1, 0
        else:
            cnt = 0
        hv.append(float(cur)); pv.append(cnt if cur == 0 else 0)
    return pd.Series(hv, index=raw_on.index), pd.Series(pv, index=raw_on.index)


def regime_calc(adj, cache: Path):
    ret = adj.pct_change(fill_method=None)
    pool = ret.where(ret.abs() < 0.25).mean(axis=1).fillna(0)
    pidx = (1 + pool).cumprod()
    b = pd.read_csv(sg.csvpath(cache, "benchmark"), parse_dates=["date"]).drop_duplicates("date").set_index("date")["adj_close"].sort_index()
    tw = b.reindex(pidx.index).ffill()
    pm, tm = pidx.rolling(REG_MA).mean(), tw.rolling(REG_MA).mean()
    A, B = pidx > pm, tw > tm
    n_on = (A.astype(int) + B.astype(int)).where(pm.notna() & tm.notna())
    hold, pend = confirm_hold((n_on > 0).astype(float).where(n_on.notna()))
    h = hold.dropna().astype(int)
    flips = h[h.diff().fillna(0) != 0]
    st = int(n_on.iloc[-1])
    run = 1
    for v in h.values[::-1][1:]:
        if v == h.iloc[-1]:
            run += 1
        else:
            break
    return dict(hold=hold, date=pidx.index[-1], state=st, pool_gap=float(pidx.iloc[-1] / pm.iloc[-1] - 1), tw_gap=float(tw.iloc[-1] / tm.iloc[-1] - 1),
                pool=pidx, pool_ma=pm, tw=tw, tw_ma=tm, flips=flips, run=run, pending=int(pend.iloc[-1]), confirm=REG_CONFIRM, n=int(adj.iloc[-1].notna().sum()), tw_last=float(tw.iloc[-1]), tw_ma_last=float(tm.iloc[-1]))


def _two_line(s, m, w=340, h=150, n=200):
    """指數(實線)與120日線(虛線)；標出每次突破/跌破的日期。"""
    s = s.dropna().tail(n)
    m = m.reindex(s.index)
    lo, hi = min(s.min(), m.min()), max(s.max(), m.max())
    padt, padb = 22, 20
    X = lambda i: i / (len(s) - 1) * (w - 8) + 4
    Y = lambda v: h - padb - (v - lo) / ((hi - lo) or 1) * (h - padt - padb)
    ps = " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(s.values))
    pm_ = " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(m.values) if pd.notna(v))
    above = (s > m).values
    c = "#2e7d32" if above[-1] else "#c0392b"
    marks, lastx, k = "", -99, 0
    for i in range(1, len(s)):
        if above[i] != above[i - 1]:
            up = bool(above[i])
            col = "#2e7d32" if up else "#c0392b"
            x, y = X(i), Y(s.values[i])
            marks += f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#fff" stroke="{col}" stroke-width="2"/>'
            if x - lastx >= 40:  # 太擠的標籤略過，只留圓點
                ty = 12 if k % 2 == 0 else 24
                anc = "end" if x > w - 40 else ("start" if x < 40 else "middle")
                marks += (f'<text x="{x:.1f}" y="{ty}" font-size="11.5" font-weight="700" fill="{col}" text-anchor="{anc}">'
                          f'{s.index[i].strftime("%m/%d")}{"站上" if up else "跌破"}</text>'
                          f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{ty + 2}" y2="{y - 5:.1f}" stroke="{col}" stroke-width="0.8" stroke-dasharray="2 2" opacity=".55"/>')
                lastx, k = x, k + 1
    ax = (f'<text x="4" y="{h - 5}" font-size="9.5" fill="#a89f88">{s.index[0].strftime("%Y/%m/%d")}</text>'
          f'<text x="{w - 4}" y="{h - 5}" font-size="9.5" fill="#a89f88" text-anchor="end">{s.index[-1].strftime("%Y/%m/%d")}</text>')
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" style="display:block;margin-top:6px">{ax}'
            f'<polyline fill="none" stroke="#b9ad8f" stroke-width="1.6" stroke-dasharray="4 3" points="{pm_}"/>'
            f'<polyline fill="none" stroke="{c}" stroke-width="2" points="{ps}"/>{marks}</svg>'
            f'<div class="lg"><span><i style="background:{c}"></i>指數</span><span><i class="dash"></i>120 日線</span><span>○ 突破／跌破日</span></div>')


REG_META = {
    2: ("green", "綠燈", "全面站上", "兩條趨勢線都在 120 日線之上。照目前名單操作：買進 / 續抱。"),
    1: ("yellow", "黃燈", "警戒，仍持有", "只有一條站上 120 日線。回測規則仍持有；若另一條也跌破就轉紅燈、下一個交易日全數出場。"),
    0: ("red", "紅燈", "空手", "股池與大盤都跌破 120 日線。目前名單僅供觀察、不要買進；已持有者依規則下一個交易日出場；之後任一條站回 120 日線，還要連續 2 個交易日都站穩，第 2 天收盤才回場。"),
}


def regime_html(R):
    cls, nm, tag, act = REG_META[R["state"]]
    lamp = "".join(f'<i class="lp {c}{" on" if c == cls else ""}"></i>' for c in ("red", "yellow", "green"))

    def gauge(title, gap, last_s, ma_s, line):
        pos = max(0, min(100, 50 + gap / 0.20 * 50))
        col = "#2e7d32" if gap > 0 else "#c0392b"
        return (f'<div class="gg"><div class="gt">{title}</div><div class="gv" style="color:{col}">{gap*100:+.1f}%</div>'
                f'<div class="gs">距 {REG_MA} 日線 · {"站上" if gap > 0 else "跌破"}</div>'
                f'<div class="gb"><span class="zero"></span><span class="mk" style="left:{pos:.0f}%;background:{col}"></span></div>'
                f'<div class="gn"><span>−20%</span><span>0</span><span>+20%</span></div>{line}</div>')

    g1 = gauge(f"股池等權指數（{R['n']} 檔平均）", R["pool_gap"], None, None, _two_line(R["pool"], R["pool_ma"]))
    g2 = gauge("加權指數 ^TWII", R["tw_gap"], None, None, _two_line(R["tw"], R["tw_ma"]))
    fl = R["flips"].tail(6)[::-1]
    items = "".join(f'<li><b>{d.date()}</b>　{"🟢 回場（站回 120 日線並確認 2 天）" if v == 1 else "🔴 轉空手（兩者都跌破）"}</li>' for d, v in fl.items())
    since = R["flips"].index[-1].date() if len(R["flips"]) else "–"
    ps = R.get("prev_state")
    chg = ""
    if ps is not None and ps != R["state"]:
        chg = (f'<div class="chg {cls}">⚠ 燈號變化：{ex.LAMP[ps].split("（")[0]} → <b>{ex.LAMP[R["state"]].split("（")[0]}</b>'
               f'（上次檢查 {R.get("prev_date")}，本次 {R["date"].date()}）</div>')
    pend = R.get("pending", 0) if R["state"] > 0 else 0
    if pend:
        tag = "站回確認中，仍空手"
        n_need = R.get("confirm", REG_CONFIRM)
        act = f"⏳ 已站回 120 日線，但目前還在<b>確認期（第 {pend}/{n_need} 天）</b>：連續 {n_need} 個交易日都站穩，第 {n_need} 天收盤才回場；期間仍空手。若中途又跌破就重算。"
    chg += (f'<div class="chg {cls}">⏳ 進場確認中（{pend}/{R.get("confirm", REG_CONFIRM)} 天）：目前仍空手，不要提前買進。</div>') if pend else ""
    return f"""{REG_START}
{chg}<div class="reg {cls}">
 <div class="rl">{lamp}</div>
 <div class="rm"><div class="rk">趨勢燈號 · {R['date'].date()} 收盤</div>
  <div class="rt">{nm}　<span>{tag}</span></div>
  <div class="ra">{act}</div>
  <div class="rs">目前狀態已持續 {R['run']} 個交易日（自 {since}）。收盤後判斷、<b>下一個交易日</b>執行。</div></div>
 <div class="rg">{g1}{g2}</div>
</div>
<details class="fold"><summary>燈號規則、回測成績與最近轉換</summary><div class="box" style="margin-top:6px">
<ul><li><b>規則</b>：股池等權指數 &gt; 120 日線，<b>或</b>加權指數 &gt; 120 日線，任一成立就持有；<b>兩者都跌破</b>當天收盤就出場；空手後任一條站回（轉黃或綠）要<b>連續 2 個交易日</b>都站穩，第 2 天收盤才回場（減少來回洗盤）。股池＝名單內全部股票的每日報酬等權平均（不是每月選的 3 檔）。</li>
<li><b>燈號本身的回測（2014-09~2026-12，只做月選股時測的）</b>：規則B 無濾網年化約 64%、最大回落 −67%；加上此燈號（含進場確認 2 天）年化約 68%、最大回落 −47%，每年進出約 4.7 次（不確認為 7 次）。樣本內／外回落分別約 −29%／−47%。</li><li><b>請注意名單偏差</b>：這份名單是事後手選的強勢股，等權指數同期年化約 19%（大盤約 12.5%）。擴大到未手選的全市場驗證，規則B 年化約 26%（加成交值／股本篩選約 35~47%）、燈號效果也較弱，所以<b>合理預期約 15~30%，且仍可能出現 −50% 以上的回落</b>。</li>
<li><b>限制</b>：濾網是看過歷史才選的；股池為事後挑選的強勢股；效果主要來自 2021–22 那一次大回檔。均線濾網比高點晚 1~2 個月才轉燈，<b>不能避開全部下跌</b>（2026-09 起的回檔，約在 10 月底才轉空手）。</li></ul>
<div style="margin-top:8px"><b>最近 6 次轉換</b></div><ul>{items}</ul></div></details>
{REG_END}"""


REG_CSS = """
.reg{display:grid;grid-template-columns:90px 1.1fr 1.5fr;gap:20px;align-items:center;background:#fffdf8;border:1px solid #e8dfcb;border-radius:16px;padding:18px 22px;box-shadow:0 1px 4px rgba(120,100,50,.1);border-left:8px solid #c9a96b}
.reg.green{border-left-color:#2e7d32}.reg.yellow{border-left-color:#d9a21b}.reg.red{border-left-color:#c0392b;background:#fff8f6}
.rl{display:flex;flex-direction:column;gap:9px;align-items:center;background:#2b2a27;border-radius:40px;padding:12px 0;width:58px;margin:0 auto}
.lp{width:34px;height:34px;border-radius:50%;opacity:.18;display:block}.lp.red{background:#e74c3c}.lp.yellow{background:#f1c40f}.lp.green{background:#2ecc71}
.lp.on{opacity:1;box-shadow:0 0 14px 3px currentColor}.lp.red.on{color:rgba(231,76,60,.7)}.lp.yellow.on{color:rgba(241,196,15,.7)}.lp.green.on{color:rgba(46,204,113,.7)}
.rm .rk{font-size:12px;color:#9a7f3d;font-weight:700;letter-spacing:1px}.rt{font-size:30px;font-weight:800;margin:2px 0}.rt span{font-size:15px;color:#7a7467;font-weight:600}
.ra{font-size:14px;margin:4px 0}.rs{font-size:12px;color:#8a8473;margin-top:6px}
.rg{display:grid;grid-template-columns:1fr 1fr;gap:16px}.gg{background:#faf5e8;border-radius:12px;padding:10px 12px}
.gt{font-size:12.5px;color:#6b5a30;font-weight:700}.gv{font-size:26px;font-weight:800;line-height:1.1}.gs{font-size:11.5px;color:#8a8473}
.gb{position:relative;height:8px;background:#efe7d3;border-radius:5px;margin:8px 0 2px}.gb .zero{position:absolute;left:50%;top:-3px;width:2px;height:14px;background:#b9ad8f}
.gb .mk{position:absolute;top:-4px;width:14px;height:16px;border-radius:5px;transform:translateX(-50%)}
.lg{display:flex;gap:12px;font-size:10.5px;color:#8a8473;margin-top:2px}.lg i{display:inline-block;width:14px;height:3px;border-radius:2px;margin-right:4px;vertical-align:middle}.lg i.dash{background:repeating-linear-gradient(90deg,#b9ad8f 0 4px,transparent 4px 7px)}
.gn{display:flex;justify-content:space-between;font-size:10px;color:#a89f88;margin-bottom:6px}
@media(max-width:900px){.reg{grid-template-columns:1fr}.rg{grid-template-columns:1fr}}
@media(max-width:700px){.reg{padding:14px 14px;gap:12px}.rl{flex-direction:row;width:auto;padding:8px 18px;gap:12px;justify-self:start;margin:0}.lp{width:26px;height:26px}.rt{font-size:26px}}
"""


def regime_page(R):
    return (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>趨勢燈號 {R["date"].date()}</title><style>{CSS}{REG_CSS}</style></head><body><div class="wrap">'
            f'<div class="hdr"><h1>趨勢燈號</h1><div><a href="index.html" class="pill">回月報</a></div></div><div style="margin-top:18px">{regime_html(R)}</div></div></body></html>')


def regime_log(R, out: Path):
    f = out / "regime_history.csv"
    R["prev_state"], R["prev_date"] = ex.prev_state(out, R["date"].date())
    row = pd.DataFrame([dict(date=str(R["date"].date()), state=R["state"], pool_gap=round(R["pool_gap"], 4), tw_gap=round(R["tw_gap"], 4))])
    old = pd.read_csv(f) if f.exists() else pd.DataFrame()
    if len(old):
        old = old[old["date"] != row["date"].iloc[0]]
    pd.concat([old, row], ignore_index=True).to_csv(f, index=False)


def regime_patch(index_f: Path, block: str):
    """只換掉 index.html 內的燈號區塊；沒有標記就回傳 False。"""
    if not index_f.exists():
        return False
    t = index_f.read_text(encoding="utf-8")
    i, j = t.find(REG_START), t.find(REG_END)
    if i < 0 or j < 0:
        return False
    index_f.write_text(t[:i] + block + t[j + len(REG_END):], encoding="utf-8")
    return True


def pick_card(r, rev_yoy, price_series, ind_count, role="買進", label=""):
    fl = flags(r, ind_count)
    bars = "".join(bar(FACTOR_ZH[f], getattr(r, "r_" + f), w) for f, w in WEIGHTS.items())
    loss = pd.isna(r.pe)
    peg = "—" if pd.isna(r.peg) or r.peg >= 1e5 else num(r.peg, 2)
    own = "" if loss or pd.isna(r.pe_pct_own) else f"・3年分位 {r.pe_pct_own*100:.0f}%"

    def scored(key, label, value, sc, note=""):
        tag = f'<span class="ft f-{FACTOR_CSS[key]}">{FACTOR_ZH[key]} {factor_share(key)}</span>'
        return cell(f"{tag}<br>{label}", value, sc, note).replace('class="m ', f'class="m s-{FACTOR_CSS[key]} ', 1)

    grid = "".join([
        scored("s_yoy_3m", "近3月營收年增", pct(r.yoy_3m, 0, True), r.s_yoy_3m),
        scored("g6", "本益比", "虧損" if loss else num(r.pe, 1) + "x", r.s_ey, f"PEG {peg}{own}"),
        scored("mom", "近6月漲幅", pct(r.mom, 0, True), r.r_mom, "不含最近1個月"),
        scored("g3", "現金流/淨利", num(r.cfo_ni, 2) + "x", r.s_cfo_ni),
        scored("g3", "自由現金流率", pct(r.fcf_margin, 1), r.s_fcf_margin),
        scored("g3", "現金流/營收", pct(r.cfo_rev, 1), r.s_cfo_rev),
    ])
    ref = "".join([
        cell("近12月營收年增", pct(r.yoy_12m, 0, True), r.s_yoy_12m),
        cell("年增為正月數", pct(r.pos12, 0), r.s_pos12, "近12個月"),
        cell("毛利率", pct(r.gm_ttm, 1), r.s_gm_ttm, f"年變動 {r.gm_chg*100:+.1f}pt" if pd.notna(r.gm_chg) else ""),
        cell("營業利益率", pct(r.om_ttm, 1), r.s_om_ttm),
        cell("ROIC(近似)", pct(r.roic, 1), r.s_roic),
        cell("ROE", pct(r.roe, 1), r.s_roe),
        cell("營收3年CAGR", pct(r.rev_cagr3, 0, True), r.s_rev_cagr3),
    ])
    warns = "".join(f'<div class="warn">⚠ {x}</div>' for x in fl)
    warns = f'<details class="more w"><summary>⚠ 注意事項 {len(fl)} 項</summary>{warns}</details>' if fl else ""
    _i, _g = str(getattr(r, "industry", "") or ""), str(getattr(r, "group", "") or "")
    ind = f" · {html.escape(_i)}" + (f" › <b>{html.escape(_g)}</b>" if _g else "") if _i else (f" · <b>{html.escape(_g)}</b>" if _g else "")
    return f"""<div class="card top"><div class="chead"><div class="rk">{label or f"第 {int(r.rank)} 名 · {role}"}</div>
<div class="nm">{html.escape(str(r.name))}{fx.badge(r.stock_id)}</div><div class="cd">{r.stock_id} {fx.klink(r.stock_id, "📈 K線")}{ind}</div>
<div style="display:flex;justify-content:space-between;align-items:flex-end;margin-top:8px"><div><div class="sc">{r.score:.0f}</div><div class="cd">綜合分(0-100)</div></div>
<div style="text-align:right"><div class="st">{stars(r.score)}</div><div class="px">收盤 <b>{r.close:,.1f}</b></div><div class="cd">近20日均成交值 {num(r.val20/1e6,0)} 百萬</div></div></div>
</div>
<div style="margin-top:10px">{bars}</div><div class="grid">{grid}</div>
<div class="refh">參考指標</div><div class="grid">{ref}</div>
<div class="sp"><div>近12個月營收年增<br>{spark_bars(rev_yoy)}</div><div>近6個月股價<br>{spark_line(price_series)}</div></div>
{warns}{fx.flag_note([r.stock_id]) if role == "買進" else ""}</div>"""


HOLD_TAG = ' <span style="background:#c9a96b;color:#fff;border-radius:10px;padding:0 7px;font-size:11.5px">目前名單</span>'
RULE_MARK = "<!--RULE-SWAP-UI6-->"  # 版面改版時換標記，下次執行會自動重畫整頁

# 版面色彩與大小選擇（素色版在下拉選單「原版素色」）
UI_CSS = """
body{background:#FCF8F0 radial-gradient(900px 420px at 8% -60px,rgba(255,178,82,.28),transparent 70%),radial-gradient(800px 400px at 96% 40px,rgba(238,110,96,.18),transparent 70%),radial-gradient(700px 500px at 60% 900px,rgba(90,160,200,.10),transparent 70%);background-repeat:no-repeat}
.hdr{position:relative;background:linear-gradient(115deg,#c9741a 0%,#d9573f 55%,#8e4a8c 100%);color:#fff;border-radius:20px;padding:20px 24px 16px;box-shadow:0 10px 26px rgba(190,95,40,.28);display:block}
.hdr h1{font-size:30px;letter-spacing:1px;padding-right:150px}.hdr .sub{color:rgba(255,255,255,.92);margin:4px 0 10px}
.hdr .pill{background:rgba(255,255,255,.18);border-color:rgba(255,255,255,.4);color:#fff}
.zsw{position:absolute;top:16px;right:18px;display:flex;gap:2px;background:rgba(255,255,255,.22);border-radius:20px;padding:3px}
.zsw button{border:0;background:transparent;color:#fff;font:700 13px/1 inherit;font-family:inherit;border-radius:16px;padding:7px 12px;cursor:pointer}
.zsw button.on{background:#fff;color:#b4531f;box-shadow:0 1px 4px rgba(0,0,0,.18)}
.hero{border-width:0 0 0 10px;box-shadow:0 6px 20px rgba(120,90,40,.14)}
.hero.green{background:linear-gradient(105deg,#dff3da,#fffdf8 62%)}.hero.yellow{background:linear-gradient(105deg,#ffedb8,#fffdf8 62%)}.hero.red{background:linear-gradient(105deg,#ffdcd4,#fffdf8 62%)}
.hero.green .ht{color:#226b27}.hero.yellow .ht{color:#9a6500}.hero.red .ht{color:#b3311f}.ht{font-size:31px}
.reg.green{background:linear-gradient(105deg,#e8f6e4,#fffdf8 55%)}.reg.yellow{background:linear-gradient(105deg,#fff2c9,#fffdf8 55%)}.reg.red{background:linear-gradient(105deg,#ffe4de,#fffdf8 55%)}
h2{border-left:0;padding-left:0;font-size:21px;display:flex;align-items:center;gap:10px}
h2::before{content:"";width:8px;height:24px;border-radius:5px;background:linear-gradient(180deg,#f0a020,#d9483a);flex:none}
.h3{color:#a5521c;font-size:16px}
.nav{gap:8px}.nav button{background:#fff;border-color:#f0d9b4;font-weight:700;transition:transform .15s,box-shadow .15s}
.nav button:hover{transform:translateY(-1px);box-shadow:0 3px 10px rgba(200,120,40,.22)}
.nav button.on{background:linear-gradient(100deg,#e68a17,#d9483a);border-color:transparent;box-shadow:0 4px 12px rgba(217,72,58,.35)}
.card{box-shadow:0 4px 16px rgba(120,90,40,.10);border-color:#f0e2c6}
.card.top{border-top:0;position:relative;overflow:hidden;padding-top:22px;transition:transform .18s,box-shadow .18s}
.card.top::before{content:"";position:absolute;left:0;right:0;top:0;height:8px;background:linear-gradient(90deg,#f5b31f,#ee7d1c)}
.picks>.card.top:nth-child(2)::before{background:linear-gradient(90deg,#2f9fd0,#3a6fc4)}
.picks>.card.top:nth-child(3)::before{background:linear-gradient(90deg,#ee6a5a,#a8489a)}
@media(hover:hover){.card.top:hover{transform:translateY(-4px);box-shadow:0 14px 30px rgba(120,90,40,.18)}}
.card.top .nm{font-size:26px}.sc{color:#c56a0c}.card.top .sc{font-size:44px}.st{color:#f5a800;text-shadow:0 1px 6px rgba(245,168,0,.35)}
.bt{height:10px}.bt span{border-radius:6px}
th{background:linear-gradient(180deg,#fdf0d2,#f8e6bd)}tbody tr:hover td{background-color:#fff6e3}
.pill{font-weight:600}details.sec{box-shadow:0 3px 12px rgba(120,90,40,.08)}
@media(max-width:700px){.hdr{padding:56px 16px 14px}.hdr h1{font-size:21px;letter-spacing:0;padding-right:0}.zsw{top:12px;right:12px}.ht{font-size:25px}.card.top .sc{font-size:38px}}
@media(prefers-reduced-motion:reduce){.card.top,.nav button{transition:none}}
@media print{.zsw{display:none}.wrap{zoom:1!important}}
"""

# 配色主題（第一個是預設）。選單順序與名稱在 THEMES，要加新配色就多加一組。
_GOLD = "linear-gradient(135deg,#f7e3a6,#d4ad5c 55%,#b8893a)"
_GOLD_TITLE = "linear-gradient(100deg,#fff6d8,#e7c578 45%,#fff0c4 70%,#cfa24e)"
_WHITE_TITLE = "linear-gradient(#fff,#fff)"
THEMES = [
    ("ink", "墨黑金", dict(grad="linear-gradient(135deg,#14120f 0%,#2a2621 58%,#453b2b 100%)", deep="#1a1713", main="#4a3c1e", accent="#c9a24f",
        line="rgba(184,137,58,.42)", hair="rgba(212,173,92,.50)", goldg=_GOLD, goldtxt="#f1d58c", navtxt="#e9dcc0", pill="#f3e3bb",
        shadow="rgba(30,24,14,.30)", shadow2="rgba(70,52,20,.16)", glow1="rgba(212,173,92,.24)", glow2="rgba(60,50,35,.12)",
        titleg=_GOLD_TITLE, titlef="none")),
    ("sapphire", "寶石藍", dict(grad="linear-gradient(135deg,#0d2668 0%,#1d4db8 55%,#3d86e0 100%)", deep="#0d2668", main="#173f9c", accent="#5b93e6",
        line="rgba(42,99,204,.28)", hair="rgba(190,220,255,.45)", goldg="linear-gradient(135deg,#ffffff,#d9eaff 55%,#a9ccf7)", goldtxt="#ffe29a",
        navtxt="#e4efff", pill="#eaf3ff", shadow="rgba(23,56,143,.30)", shadow2="rgba(23,56,143,.14)", glow1="rgba(79,151,224,.24)", glow2="rgba(42,99,204,.14)",
        titleg=_WHITE_TITLE, titlef="drop-shadow(0 2px 8px rgba(5,20,70,.45))")),
    ("sunset", "橘紅紫", dict(grad="linear-gradient(135deg,#c56a14 0%,#d04f3c 52%,#84428a 100%)", deep="#6e2f4e", main="#a8461f", accent="#e2a35c",
        line="rgba(208,100,60,.28)", hair="rgba(255,226,190,.50)", goldg="linear-gradient(135deg,#fffaf0,#ffe6bd 55%,#f7c978)", goldtxt="#ffeeb0",
        navtxt="#fff0e4", pill="#fff4e6", shadow="rgba(178,80,50,.28)", shadow2="rgba(150,70,40,.14)", glow1="rgba(255,178,82,.28)", glow2="rgba(238,110,96,.18)",
        titleg=_WHITE_TITLE, titlef="drop-shadow(0 2px 8px rgba(90,25,20,.40))")),
    ("plum", "葡萄梅紫", dict(grad="linear-gradient(135deg,#2a1540 0%,#532970 55%,#85509f 100%)", deep="#2a1540", main="#54296f", accent="#c9a24f",
        line="rgba(125,80,150,.28)", hair="rgba(230,197,131,.48)", goldg=_GOLD, goldtxt="#f3d995", navtxt="#efe4f7", pill="#f6e8c4",
        shadow="rgba(50,26,74,.30)", shadow2="rgba(60,30,85,.15)", glow1="rgba(141,88,168,.22)", glow2="rgba(212,173,92,.16)",
        titleg=_GOLD_TITLE, titlef="none")),
    ("classic", "原版素色", None),  # 不套任何配色樣式（停用 <style id="fx">），回到最早的米色版面
]


def _vars(d):
    return ";".join(f"--{k}:{v}" for k, v in d.items())


THEME_CSS = "".join(f'{":root" if i == 0 else f"html[data-theme={k}]"}{{{_vars(v)}}}\n' for i, (k, _, v) in enumerate(THEMES) if v) + """
body{background:#FCF8F0 radial-gradient(900px 420px at 8% -60px,var(--glow1),transparent 70%),radial-gradient(800px 400px at 96% 40px,var(--glow2),transparent 70%);background-repeat:no-repeat}
.hdr{background:var(--grad);box-shadow:0 14px 34px var(--shadow);padding:24px 28px 20px;border:0}
.hdr::after{content:"";position:absolute;inset:7px;border:1px solid var(--hair);border-radius:14px;pointer-events:none}
.hdr h1{font-size:32px;letter-spacing:2px;padding-right:0;width:fit-content;max-width:calc(100% - 280px);background:var(--titleg);-webkit-background-clip:text;background-clip:text;color:transparent;filter:var(--titlef)}
.hdr .sub{color:rgba(255,255,255,.86)}
.hdr .pill{background:rgba(0,0,0,.16);border:1px solid var(--hair);color:var(--pill)}
.tools{position:absolute;top:18px;right:20px;z-index:2;display:flex;gap:8px;align-items:center}
.zsw{position:static;background:rgba(0,0,0,.24);border:1px solid var(--hair)}.zsw button.on{background:var(--goldg);color:var(--deep)}
.thsel{font:700 13px/1 inherit;font-family:inherit;color:#fff;background:rgba(0,0,0,.24);border:1px solid var(--hair);border-radius:20px;padding:8px 10px;cursor:pointer}
.thsel option{background:#fffdf8;color:#2b2b2b}
.hero{border-radius:16px;box-shadow:0 0 0 1px var(--line),0 10px 24px var(--shadow2)}
.nav{background:var(--grad);border:1px solid var(--hair);border-radius:28px;padding:6px;margin:14px 0 8px;gap:4px;box-shadow:0 8px 20px var(--shadow);backdrop-filter:none}
.nav button{background:transparent;border:0;color:var(--navtxt);border-radius:22px;padding:9px 4px;letter-spacing:1px}
.nav button:hover{background:rgba(255,255,255,.10);box-shadow:none}
.nav button.on{background:var(--goldg);color:var(--deep);box-shadow:0 3px 10px rgba(0,0,0,.28)}
h2::before{width:6px;background:var(--goldg)}
h2::after{content:"";flex:1;height:1px;background:linear-gradient(90deg,var(--line),transparent)}
.h3{color:var(--main);border-bottom:2px solid var(--accent);display:inline-block;padding-bottom:3px}
details.sec>summary,details.fold>summary{color:var(--main)}
details.sec{border-color:var(--line);border-left:4px solid var(--accent)}
.card{border-color:var(--line)}
.card.top{padding:0 0 16px;border:1px solid var(--accent);border-radius:18px;box-shadow:0 10px 26px var(--shadow2)}
.card.top::before,.picks>.card.top:nth-child(n)::before{height:4px;background:var(--goldg);z-index:1}
.card.top>*:not(.chead){margin-left:18px;margin-right:18px}
.chead{background:var(--grad);color:#fff;padding:20px 18px 14px;border-bottom:2px solid var(--accent)}
.chead .rk{display:inline-block;background:var(--goldg);color:var(--deep);font-weight:800;border-radius:20px;padding:2px 11px;font-size:12px}
.chead .nm{color:#fff;font-size:28px;letter-spacing:2px;margin-top:8px}
.chead .cd,.chead .cd b,.chead .px,.chead .px b{color:rgba(255,255,255,.82)}
.chead .px b{color:#fff;font-size:17px}
.chead a{color:var(--goldtxt)!important}
.card.top .chead .sc{color:var(--goldtxt);font-size:48px;line-height:1.05;text-shadow:0 2px 12px rgba(0,0,0,.35)}
.chead .st{color:var(--goldtxt);text-shadow:0 0 10px rgba(240,200,100,.45)}
.sc{color:var(--main)}
.refh{color:var(--main);letter-spacing:2px;border-top:1px solid var(--line);padding-top:10px}
th{background:var(--deep);color:var(--goldtxt);border-bottom:2px solid var(--accent)}
.tw,.box{border-radius:12px}
@media(max-width:700px){.hdr{padding:62px 18px 18px}.hdr h1{font-size:22px;letter-spacing:0;max-width:100%}.tools{top:15px;right:16px}.nav{border-radius:22px}.nav button{font-size:13px;letter-spacing:0}.chead .nm{font-size:24px}}
@media print{.tools{display:none}}
"""

CLASSIC_CSS = """
html[data-theme=classic] .hdr{position:relative;padding-right:230px}
html[data-theme=classic] .card.top{min-width:0;overflow:hidden}
html[data-theme=classic] .tools{position:absolute;top:0;right:0;display:flex;gap:8px;align-items:center}
html[data-theme=classic] .zsw{display:flex;gap:2px;background:#f3ead6;border:1px solid #e6d8b8;border-radius:20px;padding:3px}
html[data-theme=classic] .zsw button{border:0;background:transparent;color:#7a6a45;font-weight:700;font-size:13px;font-family:inherit;border-radius:16px;padding:6px 12px;cursor:pointer}
html[data-theme=classic] .zsw button.on{background:#c9a86a;color:#fff}
html[data-theme=classic] .thsel{font-weight:700;font-size:13px;font-family:inherit;color:#7a6a45;background:#f3ead6;border:1px solid #e6d8b8;border-radius:20px;padding:8px 10px;cursor:pointer}
@media(max-width:700px){html[data-theme=classic] .hdr{padding:46px 0 0}}
@media print{html[data-theme=classic] .tools{display:none}.wrap{zoom:1!important}}
"""

# 放在 <style id="fx"> 後面：一開始就套用上次選的配色，避免先閃一下預設色
THEME_HEAD = """<script>try{var t=localStorage.getItem('pick_theme');if(t){document.documentElement.setAttribute('data-theme',t);if(t==='classic')document.getElementById('fx').media='not all'}}catch(e){}</script>"""

ZOOM_UI = ('<div class="tools"><select class="thsel" aria-label="版面配色">' + "".join(f'<option value="{k}">{n}</option>' for k, n, _ in THEMES) + '</select>'
           '<div class="zsw" role="group" aria-label="版面大小"><button type="button" data-z="0.85">小</button>'
           '<button type="button" data-z="1">中</button><button type="button" data-z="1.18">大</button></div></div>')
ZOOM_JS = """<script>(function(){var w=document.querySelector('.wrap'),bs=document.querySelectorAll('.zsw button'),K='pick_zoom',
h=document.documentElement,s=document.querySelector('.thsel');
function set(z){w.style.zoom=z;for(var i=0;i<bs.length;i++)bs[i].className=bs[i].getAttribute('data-z')===z?'on':''}
var z='1';try{z=localStorage.getItem(K)||'1'}catch(e){}set(z);
for(var i=0;i<bs.length;i++)bs[i].addEventListener('click',function(){var v=this.getAttribute('data-z');set(v);try{localStorage.setItem(K,v)}catch(e){}window.dispatchEvent(new Event('resize'))});
s.value=h.getAttribute('data-theme')||s.options[0].value;if(!s.value){s.selectedIndex=0}
s.addEventListener('change',function(){h.setAttribute('data-theme',this.value);document.getElementById('fx').media=this.value==='classic'?'not all':'all';try{localStorage.setItem('pick_theme',this.value)}catch(e){}})})();</script>"""
NAMES = {}  # 代號 -> 名稱
OUT_DIR = Path("docs")
CACHE_DIR = Path("cache")


def build_html(L, last, prev, perf_prev, rep_notes, universe_n, fresh, hist_html="", prev_src="實際記錄", reg_html="", reg_state=None, hold_html="", auto_html="", hero_html="", mon_html="", reg_pending=0, sim_open=None, light_on=True, fwd_html="", rank_block="", official=None, off_date=None, score_html="", off=None):
    top3, nxt = L.head(3), L.iloc[3:10]
    names_ = dict(zip(L["stock_id"], L["name"]))
    names_.update(NAMES)
    swapped_out = off[3] if off else {}
    swapped_in = set(off[2].loc[off[2]["since"] != str(off[1].date()), "stock_id"]) if off else set()
    live_rank = {r.stock_id: int(r.rank) for r in L.itertuples()}
    gone_ = []
    if official:
        ids = [s_ for s_ in official if s_ in live_rank]
        gone_ = [s_ for s_ in official if s_ not in live_rank]
        top3 = L.set_index("stock_id").loc[ids].reset_index()
        top3["rank"] = [official.index(s_) + 1 for s_ in ids]
    ind_count = {}
    for _c in ("industry", "group"):
        if _c in L.columns:
            ind_count.update(top3[_c][top3[_c] != ""].value_counts().to_dict())
    labels = {x.stock_id: f'持股 {int(x.rank)} · {"換股買進" if x.stock_id in swapped_in else "月選股"} {str(x.since)[5:].replace("-", "/")}' for x in off[2].itertuples()} if off else {}
    cards = "".join(pick_card(r, r.rev_yoy_series, r.px_series, ind_count, label=labels.get(r.stock_id, "")) for r in top3.itertuples())
    if official:
        now_ = "、".join(f"{r.name} 第 {live_rank[r.stock_id]} 名" for r in top3.itertuples())
        miss_ = f"（{'、'.join(gone_)} 目前不符合計分條件，卡片略過，請自行確認）" if gone_ else ""
        chg_ = "".join(f'<div class="chg green">🔁 <b>名單換股</b>　{html.escape(sw.swap_line(d_, i_, names_))}{"（依新規則回溯補記，當天沒有通知）" if i_["late"] else ""}</div>'
                       for d_, i_ in sorted(sw.SWAPS.items()) if d_ >= off_date)
        fix_note = (chg_ + f'<div class="sub" style="margin:0 0 8px">本月 <b>{off_date.date()}</b> 月選股；之後每個交易日檢查持股，{sw.RULE_TEXT}就在下一個交易日換股。卡片內的分數與股價是上次完整執行時的數值。'
                    f'目前即時排名：{now_}。{miss_}</div>')
    else:
        fix_note = ""

    # 換股指令
    cur = list(top3["stock_id"])
    rows = ""
    def info(sid):
        return perf_prev.get(sid, {})
    def money(x):
        return "–" if pd.isna(x) else f"{x:,.2f}"
    if sim_open is not None:
        # 以「策略模擬持倉」（照燈號進出）為準，而不是假設每月都進場
        prev = pd.DataFrame({"stock_id": [t["sid"] for t in sim_open]}) if sim_open else None
        perf_prev = {t["sid"]: dict(name=t["name"], ret=t["ret"], entry_date=t["entry_date"].strftime("%m/%d"), entry_px=t["entry_px"],
                                    now_px=t["exit_px"], now_date=t["exit_date"].strftime("%m/%d")) for t in sim_open}
        prev_src = "策略模擬"
    if prev is not None:
        prev_ids = list(prev["stock_id"])
        for sid in prev_ids:
            if sid not in cur:
                pr = info(sid)
                rows += (f'<tr><td class="l sell">賣出</td><td class="l">{sid} {html.escape(str(pr.get("name","")))}{fx.badge(sid)} {fx.klink(sid)}</td><td>{pr.get("entry_date","–")}</td><td>{money(pr.get("entry_px"))}</td>'
                         f'<td>{money(pr.get("now_px"))}<br><small>{pr.get("now_date","")}</small></td><td class="{"up" if (pr.get("ret") or 0) > 0 else "dn"}"><b>{pct(pr.get("ret"),1,True)}</b></td><td class="l">{"換股：" + swapped_out[sid] if sid in swapped_out else "月選股未再入選"}，下一個交易日賣出</td></tr>')
        for r in top3.itertuples():
            if r.stock_id in prev_ids:
                pr = info(r.stock_id)
                rows += (f'<tr><td class="l hold">續抱</td><td class="l">{r.stock_id} {html.escape(str(r.name))}{fx.badge(r.stock_id)} {fx.klink(r.stock_id)}</td><td>{pr.get("entry_date","–")}</td><td>{money(pr.get("entry_px"))}</td>'
                         f'<td>{money(pr.get("now_px"))}<br><small>{pr.get("now_date","")}</small></td><td class="{"up" if (pr.get("ret") or 0) > 0 else "dn"}"><b>{pct(pr.get("ret"),1,True)}</b></td><td class="l">仍在名單（分數 {r.score:.0f}）</td></tr>')
            else:
                rows += f'<tr><td class="l buy">買進</td><td class="l">{r.stock_id} {html.escape(str(r.name))}{fx.badge(r.stock_id)} {fx.klink(r.stock_id)}</td><td>下一個交易日</td><td>–</td><td>–</td><td>–</td><td class="l">{"換股遞補" if r.stock_id in swapped_in else "月選股新進"}，分數 {r.score:.0f}</td></tr>'
        src_note = ("上期持股為你的<b>實際記錄</b>" if prev_src == "實際記錄" else "上期持股是<b>策略模擬持倉</b>（照燈號進出，空手月份不持股）" if prev_src == "策略模擬" else "你尚無實際記錄，上期持股是<b>回測模擬</b>（假設你上月已依策略買進）")
        note = f"{src_note}；{"上次訊號日 " + str(prev["date"].iloc[0]) if "date" in prev.columns else "持倉依策略模擬"}。報酬 = 入場日收盤 → 最新收盤，未含股利與交易成本"
    else:
        for r in top3.itertuples():
            rows += f'<tr><td class="l buy">買進</td><td class="l">{r.stock_id} {html.escape(str(r.name))}{fx.badge(r.stock_id)} {fx.klink(r.stock_id)}</td><td>下一個交易日</td><td>–</td><td>–</td><td>–</td><td class="l">首次執行，分數 {r.score:.0f}</td></tr>'
        note = "尚無上期紀錄"
    olines = []
    if prev is not None:
        for sid in prev["stock_id"]:
            if sid not in cur:
                olines.append(f'賣出 {sid} {info(sid).get("name", "")}'.strip())
    for r in top3.itertuples():
        if prev is None or r.stock_id not in list(prev["stock_id"]):
            olines.append(f"買進 {r.stock_id} {r.name}")
    olines.sort(key=lambda x: 0 if x.startswith("賣") else 1)
    order = (f'<div class="tw"><table><tr><th class="l">動作</th><th class="l">股票</th><th>入場日</th><th>入場價</th><th>最新價</th><th>持有報酬</th><th class="l">原因</th></tr>{rows}</table></div>'
             f'<div class="sub" style="margin-top:6px">{note}。操作時點：本報告出爐後的下一個交易日，三檔等權重（各 1/3）。更早的紀錄見下方「歷史換股紀錄」。</div>'
             + fx.copy_btn(olines, "📋 複製換股清單") + (f'<a href="{fx.KLINE}" target="_blank" rel="noopener" style="font-size:13px;color:#1f6fa8">開啟 K 線看盤頁</a>' if olines else "")
             + fx.flag_note([r.stock_id for r in top3.itertuples()]))

    if sim_open is not None and not light_on:
        why = "燈號紅燈（股池與大盤都跌破 120 日線）" if not reg_pending else f"燈號已站回 120 日線，但還在進場確認期（第 {reg_pending}/{REG_CONFIRM} 天）"
        order = (f'<div class="box"><b>本月沒有換股動作：目前空手。</b>{why}，依規則不進場；策略模擬持倉目前沒有任何持股，所以也沒有要賣的。'
                 f'<br>要等燈號轉回並確認完成，才會依當時最新名單進場。上方目前名單與下方排名只是觀察名單。</div>')

    # 前 10 名表
    def c(v, sc):
        return f'class="c-{tier(sc)}"' if pd.notna(sc) else ""
    trs = ""
    for r in L.head(10).itertuples():
        L_ = lambda lab, v, cl="": f'<td data-l="{lab}" {cl}>{v}</td>'
        trs += (f'<tr><td class="l"><b>{int(r.rank)}</b> {r.stock_id} {html.escape(str(r.name))}{fx.badge(r.stock_id)} {fx.klink(r.stock_id)}{HOLD_TAG if official and r.stock_id in official else ""}<br><small style="color:#8a8473">{html.escape(str(getattr(r, "group", "") or getattr(r, "industry", "")))}</small></td>'
                + L_("綜合分", f"<b>{r.score:.0f}</b>") + L_("評等", stars(r.score))
                + L_("營收加速（權重2）", f"{r.r_s_yoy_3m:.0f}", c(0, r.r_s_yoy_3m)) + L_("現金流", f"{r.r_g3:.0f}", c(0, r.r_g3)) + L_("估值便宜", f"{r.r_g6:.0f}", c(0, r.r_g6))
                + L_("動能", f"{r.r_mom if pd.notna(r.r_mom) else 0:.0f}", c(0, r.r_mom))
                + L_("近3月營收年增", pct(r.yoy_3m, 0, True)) + L_("毛利率", pct(r.gm_ttm, 1)) + L_("現金流/淨利", f"{num(r.cfo_ni, 2)}x")
                + L_("本益比", num(r.pe, 1) if pd.notna(r.pe) else "虧損") + L_("6月漲幅", pct(r.mom, 0, True)) + L_("收盤", f"{r.close:,.1f}") + L_("20日均值(百萬)", num(r.val20 / 1e6, 0)) + '</tr>')
    table10 = ('<div class="tw"><table class="t10"><tr class="h"><th class="l">股票</th><th>綜合分</th><th>評等</th><th>營收加速<br><small>權重2</small></th><th>現金流</th><th>估值便宜</th><th>動能</th>'
               '<th>近3月營收年增</th><th>毛利率</th><th>現金流/淨利</th><th>本益比</th><th>6月漲幅</th><th>收盤</th><th>20日均值(百萬)</th></tr>' + trs + '</table></div>'
               f'<div class="sub" style="margin-top:6px">此表每次完整執行時依最新資料重排，名次變動本身不換股；持股以上方「目前名單」為準，只有月選股或持股觸發換股條件（{sw.RULE_TEXT}）才換。</div>')

    ym = pd.Timestamp(last).strftime("%Y年%m月")
    red_note = (f'<div class="warn" style="font-size:14px;margin:12px 0 0"><b>{"紅燈" if reg_state == 0 else "進場確認期"}：本月建議空手。</b>下方名單與換股指令是「若要持有」的排名結果，僅供觀察；轉回黃／綠燈、且連續 2 個交易日站穩（確認期結束）再依名單進場。</div>'
                if (reg_state == 0 or reg_pending) else "")
    html_ = f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>每月選股報告 {ym}</title><style>{CSS}{REG_CSS}{CLASSIC_CSS}</style><style id="fx">{UI_CSS}{THEME_CSS}</style>{THEME_HEAD}</head><body>{RULE_MARK}<div class="wrap">
<div class="hdr">{ZOOM_UI}<div><h1>每月選股報告 · {ym}</h1>
<div class="sub">訊號日 {pd.Timestamp(last).date()} 收盤 ｜ 股票池 {universe_n} 檔 ｜ 規則 B：2×營收加速 + 現金流 + 估值便宜 + 動能 ｜ 動能分掉 {sw.MOM_DROP} 或估值分掉 {sw.VAL_DROP} 即換股</div></div>
<div><span class="pill">月選股：每月 11 日後第一個交易日</span><span class="pill">換股／燈號：每個交易日檢查</span>{"<span class=pill style=background:#fdf0e4;color:#8a4b14>預覽：訊號日早於11日</span>" if pd.Timestamp(last).day < 11 else ""}<span class="pill">最多持有 3 檔等權</span><span class="pill">不設停損</span></div></div>{ZOOM_JS}

{hero_html}
<div class="nav" id="tabnav"><button type="button" data-t="1">今日操作</button><button type="button" data-t="2">持倉追蹤</button><button type="button" data-t="3">候選排名</button><button type="button" data-t="4">歷史說明</button></div>
<div class="sub" style="margin:8px 0 0">合理預期年化約 <b>15–30%</b>，仍可能出現 <b>50% 以上</b>的回落；回測的 60% 以上是事後挑選的結果，已高估（細節見「歷史說明」分頁的「回測摘要與限制」）。</div>
<div class="tabp" data-t="1"><h2 id="s-light" style="margin-top:22px">趨勢燈號</h2>{reg_html}
{red_note}
<h2 id="s-pick">目前該持有什麼</h2>{fix_note}<div class="picks">{cards}</div>
{SCORE_START}{score_html}{SCORE_END}
<h2 id="s-order">換股指令</h2>{order}</div>
<div class="tabp" data-t="2"><a id="s-hold"></a>{auto_html}
{mon_html}
<a id="s-fwd"></a>{fwd_html}
{hold_html}</div>
<div class="tabp" data-t="3"><h2 id="s-top10" style="margin-top:22px">即時排名前 10 名 <small style="font-size:13px;color:#8a4b14;font-weight:600">名次本身不觸發換股</small></h2>{table10}

<a id="s-rank"></a>{rank_block}</div>
<div class="tabp" data-t="4"><h2 id="s-hist" style="margin-top:22px">歷史換股紀錄</h2>{ex.HIST_START}{hist_html}{ex.HIST_END}

<h2>過往月報</h2>{ex.archive_html(OUT_DIR)}

<h2>資料健康度</h2>{ex.health_html(CACHE_DIR)}

<a id="s-read"></a><details class="sec"><summary>這份報告怎麼讀（點開）</summary><div class="box"><ul>
<li><b>綜合分</b>：四個因子各自在股票池中排 0~100 百分位，營收加速算 2 份，其餘各 1 份，加權平均。分數是相對排名，不是目標價。</li>
<li><b>顏色</b>：綠 ≥70、黃 40~70、紅 &lt;40（相對同股票池的位置）。台股慣例，紅色柱＝營收年增為正、綠色柱＝為負。</li>
<li><b>資料時點</b>：{fresh}</li>
<li><b>什麼時候換股</b>：(1) 每月 11 日後第一個交易日做月選股，取前 3 名；(2) 之後每個交易日檢查持股，{sw.RULE_TEXT}（任一項成立），下一個交易日賣掉那一檔，換上當天排名最高、未持有、且本期沒被換掉過的股票。被換掉的股票到下次月選股前不再買回；每次月選股時進場分數重新起算。</li>
<li><b>進場分數</b>：該股被選入那天的動能分、估值分。掉的是百分位分數，不是股價跌幅。</li>
</ul></div></details>

<details class="sec"><summary>回測摘要與限制（務必閱讀，點開）</summary><div class="box"><ul>
<li><b>現行規則（月選股＋分數掉落換股）</b>，2019–2026、等權 3 檔、扣手續費與證交稅、含趨勢燈號：年化約 124%、最大回落約 −37%；同期只做月選股是年化約 110%、最大回落 −46%。不看燈號則是 107%／−62% 對 96%／−69%。每邊再加 0.3% 滑價後，現行規則年化約 108%。並非每年都贏：2024、2025 年落後只做月選股。</li>
<li><b>這些數字不能當成預期</b>：規則與換股門檻都是看過歷史後挑的（40／20 是從多組門檻中選出），選股規則本身也是從 2,186 種搭配中挑出；<b>合理期望遠低於回測，且仍可能出現 50% 以上的回落</b>。</li>
<li>停損、停利（−5% 到 −30%、+15% 到 +50%）都讓報酬與 Sharpe 變差，因此規則不設停損，也無法保護你免於大回落；若無法承受，請降低投入資金比例。</li>
<li>股票池是你挑選的相對強勢股，帶有「事後挑強者」的偏差，會讓回測偏樂觀；另有倖存者偏差（已下市者不在內）。</li>
<li>只持有 3 檔，單一股票或單一題材（例如記憶體、航運）可以主導績效，請留意上方的集中度與流動性警示。</li></ul></div></details></div>
<div class="foot">本報告為歷史統計與機械式排名，不是投資建議，不保證未來報酬。資料來源：FinMind、Yahoo Finance；財報以法定公告期限後才視為已知，月營收次月 11 日後視為已知。</div>
</div><script>(function(){{var nav=document.getElementById('tabnav');if(!nav)return;var bs=nav.querySelectorAll('button'),ps=document.querySelectorAll('.tabp');
function mark(t){{for(var i=0;i<bs.length;i++)bs[i].className=bs[i].getAttribute('data-t')===t?'on':''}}
function spy(){{var cur='1',h=nav.offsetHeight+24;for(var j=0;j<ps.length;j++){{if(ps[j].getBoundingClientRect().top<=h)cur=ps[j].getAttribute('data-t')}}
 if(window.innerHeight+window.pageYOffset>=document.body.scrollHeight-4)cur='4';mark(cur)}}
for(var i=0;i<bs.length;i++)bs[i].addEventListener('click',function(){{var t=this.getAttribute('data-t');
 for(var j=0;j<ps.length;j++)if(ps[j].getAttribute('data-t')===t){{var y=ps[j].getBoundingClientRect().top+window.pageYOffset-nav.offsetHeight-6;window.scrollTo({{top:Math.max(y,0),behavior:'smooth'}})}}}});
window.addEventListener('scroll',spy,{{passive:true}});window.addEventListener('resize',spy);spy()}})();</script></body></html>"""
    return html_


def history_block(sigs_auto, raw, adj, R, names, since=None):
    """績效走勢 + 燈號版進出場明細 + 原始每期明細；同時回傳『策略模擬持倉』區塊與今日模擬進出場事件。"""
    periods = build_periods(sigs_auto, raw, adj)
    trades, now = ex.auto_sim(sigs_auto, raw, adj, R["hold"], names)
    eq_html = ex.equity_html(periods, adj, R, build_periods([x for x in sigs_auto if x[0] not in sw.SWAPS], raw, adj))
    detail = ex.auto_detail_html(sigs_auto, trades, names)
    old = render_history(periods, names)
    hist = ((f'<h3 class="h3">績效走勢</h3>{eq_html}' if eq_html else "")
            + ex.month_diff_html(periods, names)
            + f'<h3 class="h3">燈號進出場明細（照燈號操作的模擬結果）</h3>{detail}'
            + f'<details class="fold"><summary>參考：不看燈號、每次都進場的每期明細（含換股）</summary>{old}</details>')
    mon = ex.monitor_calc(trades, adj, R, since)
    try:
        # sigs_auto 裡的實際紀錄只有「月選股」與「換股」兩種（月中重跑不寫入）
        fper = [p for p in periods if p["rows"]]
        de = ex._daily_equity(fper, adj, R["hold"])
        dw = ex._daily_equity(fper, adj, R["hold"], weights=(0.4, 0.4, 0.2))
        if de is not None:
            base_, filt_, h_ = de
            tw_ = R["tw"].reindex(base_.index).ffill().bfill()
            fx.forward_update(OUT_DIR, dict(strat=filt_, w442=dw[1], orig=base_, tw=tw_), h_.shift(1).fillna(1))
    except Exception as e_:  # noqa: BLE001
        print("前瞻績效記錄略過：", type(e_).__name__, e_)
    X = dict(fwd=fx.forward_html(OUT_DIR), hero=ex.hero_html(R, now, trades, mon) if now else "", mon=ex.monitor_html(mon), mon_d=mon, trades=trades, now=now)
    return hist, ex.auto_now_html(trades, now, R), (ex.auto_events(trades, now["last"]) if now else []), X


def load_sim_sigs(out: Path):
    f = out / "sim_sigs.json"
    if not f.exists():
        return None
    res = []
    for x in json.loads(f.read_text(encoding="utf-8")):
        d = pd.Timestamp(x[0])
        if len(x) > 3 and x[3]:
            sw.SWAPS[d] = x[3]
        res.append((d, x[1], [(a, b) for a, b in x[2]]))
    return res


def save_sim_sigs(out: Path, sim):
    data = [[str(d.date()), src, [[a, float(b)] for a, b in pk], sw.SWAPS.get(d)] for d, src, pk in sim]
    (out / "sim_sigs.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def data_gate(cache: Path, out: Path):
    """資料不齊就不更新頁面（保留上一次結果）。超過 4 天都不齊就讓 Actions 失敗並通知。"""
    import update_data

    f = out / "regime_history.csv"
    published = str(pd.read_csv(f)["date"].max()) if f.exists() else None
    why = update_data.data_problem(cache, published)
    if not why:
        return True
    if published and (pd.Timestamp.now(tz="Asia/Taipei").tz_localize(None) - pd.Timestamp(published)).days > 4:
        raise RuntimeError("資料連續多天不齊：" + why)
    print("::warning::資料不齊，本次不更新頁面：" + why)
    (out / "alert_changed.txt").write_text("0", encoding="utf-8")  # 避免重寄上一次的通知
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default="cache")
    ap.add_argument("--out", default="docs")
    ap.add_argument("--token", default="")
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--force", action="store_true", help="本月已出過報告也重做")
    ap.add_argument("--holdings", default="holdings.csv", help="你的實際持股紀錄（可選）")
    ap.add_argument("--keep-alert", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--weekly", action="store_true", help="每週模式：平常只更新燈號；每月 11 日後第一次執行才出完整月報")
    a = ap.parse_args()
    cache, out = Path(a.cache), Path(a.out)
    global OUT_DIR, CACHE_DIR
    OUT_DIR, CACHE_DIR = out, cache
    (out / "history").mkdir(parents=True, exist_ok=True)

    today = pd.Timestamp.now(tz="Asia/Taipei")
    ym = today.strftime("%Y-%m")
    idx_f = out / "index.html"
    try:
        if a.no_fetch:
            fx.load_flags(out)
        else:
            _ids = pd.read_csv(sg.csvpath(cache, "universe"), dtype={"stock_id": str})["stock_id"]
            print(fx.fetch_flags(_ids, out))
    except Exception as e_:  # noqa: BLE001
        print("處置／注意股標記略過：", type(e_).__name__)
    if a.weekly:
        import update_data

        rec_mode = today.day >= 11 and not (out / "history" / f"{ym}.html").exists()  # 本月月報還沒出 → 這次出完整月報
        need = (REG_START, ex.HOLD_START, ex.AUTO_START, ex.HIST_START, ex.HERO_START, ex.MON_START, ex.ARCH_START)
        need += (RULE_MARK,)  # 舊版頁面沒有這個標記 -> 改出一次完整頁，重算回測段的換股紀錄
        has_marker = idx_f.exists() and all(m in idx_f.read_text(encoding="utf-8") for m in need) and (out / "sim_sigs.json").exists()
        if not a.no_fetch:
            update_data.update_all(cache, a.token, light=not rec_mode)
            if not data_gate(cache, out):
                return 0
        if not rec_mode and has_marker:
            adj_l, raw_l = light_adj(cache)
            R = regime_calc(adj_l, cache)
            regime_log(R, out)
            (out / "regime.html").write_text(regime_page(R), encoding="utf-8")
            regime_patch(idx_f, regime_html(R))
            names_l = pd.read_csv(sg.csvpath(cache, "universe"), dtype={"stock_id": str}).set_index("stock_id")["name"].to_dict()
            h = sw.freeze(sw.load_hist(out / "picks_history.csv"))
            h, made = sw.catch_up(h, cache, raw_l, adj_l, WEIGHTS, names_l)
            sw.save_hist(h, out / "picks_history.csv")
            sw.register(h)
            off = sw.official(h)
            act_l = sw.act_sigs(h)
            fa = min([x[0] for x in act_l], default=None)
            sigs_l = sorted([x for x in (load_sim_sigs(out) or []) if fa is None or x[0] < fa] + act_l, key=lambda x: x[0])
            hist_l, auto_l, ev, X = history_block(sigs_l, raw_l, adj_l, R, names_l, since=fa)
            ex.block_patch(idx_f, ex.HIST_START, ex.HIST_END, f"{ex.HIST_START}{hist_l}{ex.HIST_END}")
            ex.block_patch(idx_f, ex.HERO_START, ex.HERO_END, X["hero"])
            ex.block_patch(idx_f, ex.MON_START, ex.MON_END, X["mon"])
            if fx.FWD_START in idx_f.read_text(encoding="utf-8"):
                ex.block_patch(idx_f, fx.FWD_START, fx.FWD_END, X["fwd"])
            ex.block_patch(idx_f, ex.ARCH_START, ex.ARCH_END, ex.archive_html(out))
            if ex.HEALTH_START in idx_f.read_text(encoding="utf-8"):
                ex.block_patch(idx_f, ex.HEALTH_START, ex.HEALTH_END, ex.health_html(cache))
            ex.block_patch(idx_f, ex.AUTO_START, ex.AUTO_END, auto_l)
            if SCORE_START in idx_f.read_text(encoding="utf-8"):
                try:
                    _, L_, last_, _, _, _, _ = compute(cache)
                    ex.block_patch(idx_f, SCORE_START, SCORE_END, f"{SCORE_START}{score_track(out, L_, last_, names_l, off)}{SCORE_END}")
                except Exception as e_:  # noqa: BLE001
                    print("::warning::分數追蹤略過：", type(e_).__name__, e_)
            hd = ex.load_holdings(Path(a.holdings))
            ex.holdings_patch(idx_f, ex.holdings_html(hd, raw_l, names_l, out, R["state"]))
            tips = ex.holdings_calc(hd, raw_l, names_l, out, R["state"])[2]
            ex.write_alert(out, R, tips, events=ev, mon=X["mon_d"], swaps=made)
            ex.write_open(out, X)
            if made:  # 換股了：卡片要換人，重畫整頁
                print(f"觸發換股 {len(made)} 次，重畫整頁")
                sys.argv = [sys.argv[0], "--cache", a.cache, "--out", a.out, "--holdings", a.holdings, "--no-fetch", "--force", "--keep-alert"]
                return main()
            print(f"燈號更新：{R['date'].date()} {REG_META[R['state']][1]} 股池 {R['pool_gap']:+.1%} 大盤 {R['tw_gap']:+.1%}；今日模擬進出場 {len(ev)} 筆")
            return 0
        print("本次出完整月報" if rec_mode else "首頁尚無燈號區塊，改出完整頁（預覽）")
    else:
        if not a.force and not a.no_fetch and (out / "history" / f"{ym}.html").exists():
            print(f"{ym} 的報告已存在，略過（要重做請加 --force）")
            return 0
        if not a.no_fetch:
            import update_data

            update_data.update_all(cache, a.token)
            if not data_gate(cache, out):
                return 0

    P, L, last, px, raw, rep, adj = compute(cache)
    u = pd.read_csv(sg.csvpath(cache, "universe"), dtype={"stock_id": str}).set_index("stock_id")
    L["industry"] = L["stock_id"].map(u["industry"]).fillna("") if "industry" in u.columns else ""
    gf = Path(__file__).resolve().parent / "groups.csv"  # 人工族群分類，可自行編輯
    gm = pd.read_csv(gf, dtype={"stock_id": str}).set_index("stock_id")["group"] if gf.exists() else pd.Series(dtype=str)
    L["group"] = L["stock_id"].map(gm).fillna("")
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
    NAMES.update(names)
    hist_f = out / "picks_history.csv"
    lp0 = pd.Timestamp(last)
    is_preview = lp0.day < 11  # 預覽版只更新首頁，不寫入歷史，也不佔用當月名額
    h = sw.freeze(sw.load_hist(hist_f))
    # 本月月選股＝本月 11 日後第一次產生的結果；11 日以前沿用上一期
    month_done = bool(((h["kind"] == "月選") & (h["date"].str[:7] == lp0.strftime("%Y-%m")) & (h["date"] <= str(lp0.date()))).any())
    new_month = not is_preview and not month_done
    h, made = sw.catch_up(h, cache, raw, adj, WEIGHTS, names, stop=lp0 if new_month else None)  # 月中換股（含漏跑的日子）
    if new_month:
        F = sw.daily_factors(cache, raw, adj, [lp0], WEIGHTS)
        rows = []
        for r in L.head(3).itertuples():
            info = F[lp0][1].get(r.stock_id) if lp0 in F else None
            rows.append(dict(date=str(lp0.date()), rank=int(r.rank), stock_id=r.stock_id, name=names.get(r.stock_id, ""), close=r.close, score=r.score, kind="月選",
                             since=str(lp0.date()), mom0=round(info["mom"], 2) if info else np.nan, val0=round(info["val"], 2) if info else np.nan, sold="", why="", late=0))
        h = pd.concat([h, pd.DataFrame(rows)], ignore_index=True) if len(h) else pd.DataFrame(rows, columns=sw.HIST_COLS)
    if len(h):
        sw.save_hist(h, hist_f)
    sw.register(h)
    off = sw.official(h)
    act = sw.act_sigs(h)
    if off:
        off_date = off[0]
        off_picks = [(r.stock_id, float(r.score)) for r in off[2].itertuples()]
        month_date = off[1]
    else:
        off_date = month_date = lp0
        off_picks = [(r.stock_id, float(r.score)) for r in L.head(3).itertuples()]
    official = [s_ for s_, _ in off_picks]
    for s_ in official:  # 目前名單的圖表資料（即使已掉出即時前 10 名）
        if s_ not in ys and s_ in set(L["stock_id"]):
            g = rv[rv["stock_id"] == s_].sort_values(["revenue_year", "revenue_month"]).set_index(["revenue_year", "revenue_month"])["revenue"]
            ys[s_] = (g / g.shift(12) - 1).tail(12).tolist()
            ps[s_] = raw[s_].dropna().tail(126).tolist() if s_ in raw.columns else []
    L["rev_yoy_series"] = L["stock_id"].map(ys)
    L["px_series"] = L["stock_id"].map(ps)

    first_act = min([x[0] for x in act], default=None)
    sim = [x for x in sim_history(P, adj, last) if first_act is None or x[0] < first_act]
    sim = [x for x in sim if first_act is not None or x[0].to_period("M") < off_date.to_period("M")]
    if sim:  # 回測段的月中換股：逐日重算因子分
        end = first_act if first_act is not None else raw.index[-1] + pd.Timedelta(days=1)
        days = raw.index[(raw.index >= sim[0][0]) & (raw.index < end)]
        sim = sw.sim_swaps(sim, sw.daily_factors(cache, raw, adj, days, WEIGHTS), raw.index, end)
    act = [x for x in act if x[0] < off_date]  # 目前這一期不算「上期」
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
    R = regime_calc(adj, cache)
    regime_log(R, out)
    cur_sig = [] if off is None else [(off_date, "實際記錄", off_picks)]
    sigs_auto = sorted([x for x in sigs if x[0] < off_date] + cur_sig, key=lambda x: x[0])
    save_sim_sigs(out, sim)
    hist_html, auto_html, ev, X = history_block(sigs_auto, raw, adj, R, names, since=first_act if first_act is not None else (off_date if cur_sig else None))
    hd = ex.load_holdings(Path(a.holdings))

    from update_data import expected_quarter

    lp = pd.Timestamp(last)
    rev_m = (lp - pd.Timedelta(days=10)).to_period("M") - 1  # 次月 11 日起才視為已知
    eq = pd.Timestamp(expected_quarter(lp))
    fresh = (f"月營收至 {rev_m.year}年{rev_m.month}月；財報採用 {eq.year}年Q{(eq.month-1)//3+1}"
             f"（法定期限後才視為已知）；股價至 {lp.date()}")
    if lp.day < 11:
        fresh += "。<b>注意：訊號日早於 11 日，本期部分公司月營收尚未公布，這是預覽版</b>"
    (out / "regime.html").write_text(regime_page(R), encoding="utf-8")
    L.drop(columns=["rev_yoy_series", "px_series"]).head(30)[["rank", "stock_id", "name", "score", "close", "yoy_3m", "gm_ttm", "cfo_ni", "pe", "mom", "val20"]].to_csv(out / "latest_top30.csv", index=False, encoding="utf-8-sig")
    hold_html = ex.holdings_html(hd, raw, names, out, R["state"])
    try:
        rk = fx.rank_history(P, adj, last, WEIGHTS)
        rank_block = fx.rank_html(rk, L, names, last)
    except Exception as e_:  # noqa: BLE001
        print("排名歷史略過：", type(e_).__name__, e_)
        rank_block = ""
    score_html = score_track(out, L, last, names, off)
    page = build_html(L, last, prev, perf_prev, rep, len(L), fresh, hist_html, prev_src, regime_html(R), R["state"], hold_html, auto_html, X["hero"], X["mon"], R.get("pending", 0),
                      [t for t in X["trades"] if t["open"]] if X["now"] else None, bool(X["now"].get("light_on", True)) if X["now"] else True, X["fwd"], rank_block, official, month_date, score_html, off)
    (out / "index.html").write_text(page, encoding="utf-8")
    ymk = pd.Timestamp(last).strftime("%Y-%m")
    if not is_preview:
        (out / "history" / f"{ymk}.html").write_text(page, encoding="utf-8")

    ex.block_patch(out / "index.html", ex.ARCH_START, ex.ARCH_END, ex.archive_html(out))
    L.drop(columns=["rev_yoy_series", "px_series"]).head(30)[["rank", "stock_id", "name", "score", "close", "yoy_3m", "gm_ttm", "cfo_ni", "pe", "mom", "val20"]].to_csv(out / "latest_top30.csv", index=False, encoding="utf-8-sig")
    tips = ex.holdings_calc(hd, raw, names, out, R["state"])[2]
    if not a.keep_alert:  # 換股重畫時保留剛寫好的通知
        ex.write_alert(out, R, tips, L.set_index("stock_id").loc[[s_ for s_ in official if s_ in set(L["stock_id"])]].reset_index(), monthly=new_month, events=ev, mon=X["mon_d"], swaps=made)
    ex.write_open(out, X)
    print(f"完成：{out/'index.html'}")
    print(L.head(10)[["rank", "stock_id", "name", "score", "close"]].round(1).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
