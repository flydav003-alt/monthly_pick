"""月報的附加功能：持股損益追蹤、燈號轉換通知、績效權益曲線。"""
import html
import json
from pathlib import Path

import numpy as np
import pandas as pd

BUY, SELL = 0.001425, 0.001425 + 0.003  # 手續費 / 手續費+證交稅（未計券商折讓）
DASH = 'stroke-dasharray="4 3"'
HOLD_START, HOLD_END = "<!--HOLD-->", "<!--/HOLD-->"
HOLD_COLS = ["stock_id", "buy_date", "buy_price", "shares", "sell_date", "sell_price", "note"]


def _p(x, d=1, sign=True):
    if x is None or pd.isna(x):
        return "–"
    return f"{x*100:+.{d}f}%" if sign else f"{x*100:.{d}f}%"


def _cls(x):
    return "up" if (x or 0) > 0 else "dn"  # 台股慣例：紅漲綠跌


# ───────────────────────── 1. 持股損益追蹤 ─────────────────────────
def load_holdings(path: Path):
    if not path.exists():
        return pd.DataFrame(columns=HOLD_COLS)
    try:
        h = pd.read_csv(path, dtype={"stock_id": str}, encoding="utf-8-sig")
    except Exception:
        return pd.DataFrame(columns=HOLD_COLS)
    h = h.dropna(subset=["stock_id"]).copy()
    for c in HOLD_COLS:
        if c not in h.columns:
            h[c] = np.nan
    h["stock_id"] = h["stock_id"].astype(str).str.strip()
    for c in ("buy_price", "shares", "sell_price"):
        h[c] = pd.to_numeric(h[c], errors="coerce")
    h["buy_date"] = pd.to_datetime(h["buy_date"], errors="coerce")
    h["sell_date"] = pd.to_datetime(h["sell_date"], errors="coerce")
    return h[h["buy_price"].notna()]


def _rank_map(out: Path):
    f = out / "latest_top30.csv"
    if not f.exists():
        return {}
    d = pd.read_csv(f, dtype={"stock_id": str})
    return dict(zip(d["stock_id"], d["rank"].astype(int)))


def holdings_calc(h, raw, names, out, state):
    """回傳 (open 清單, closed 清單, 提示文字清單)。"""
    ranks = _rank_map(out)
    last_d = raw.index[-1]
    opn, cls_, tips = [], [], []
    for r in h.itertuples():
        sid = r.stock_id
        if pd.notna(r.sell_date) and pd.notna(r.sell_price):
            net = r.sell_price * (1 - SELL) / (r.buy_price * (1 + BUY)) - 1
            amt = (r.sell_price * (1 - SELL) - r.buy_price * (1 + BUY)) * r.shares if pd.notna(r.shares) else np.nan
            cls_.append(dict(sid=sid, name=names.get(sid, ""), bd=r.buy_date, sd=r.sell_date, bp=r.buy_price, sp=r.sell_price,
                             gross=r.sell_price / r.buy_price - 1, net=net, amt=amt, days=(r.sell_date - r.buy_date).days if pd.notna(r.buy_date) else np.nan))
            continue
        if sid not in raw.columns or raw[sid].dropna().empty:
            continue
        now = float(raw[sid].dropna().iloc[-1])
        net = now * (1 - SELL) / (r.buy_price * (1 + BUY)) - 1
        amt = (now * (1 - SELL) - r.buy_price * (1 + BUY)) * r.shares if pd.notna(r.shares) else np.nan
        rk = ranks.get(sid)
        if state == 0:
            st, tone = "紅燈：依規則應出場", "exit"
        elif rk is not None and rk <= 3:
            st, tone = f"仍在前 3 名（第 {rk} 名）→ 續抱", "keep"
        elif rk is not None:
            st, tone = f"已掉到第 {rk} 名 → 月報換股時賣出", "exit"
        else:
            st, tone = "不在前 10 名 → 月報換股時賣出", "exit"
        if state == 0 or rk is None or rk > 3:
            tips.append(f"{sid} {names.get(sid, '')}：{st}（損益 {net*100:+.1f}%）")
        opn.append(dict(sid=sid, name=names.get(sid, ""), bd=r.buy_date, bp=r.buy_price, now=now, gross=now / r.buy_price - 1, net=net,
                        amt=amt, shares=r.shares, days=(last_d - r.buy_date).days if pd.notna(r.buy_date) else np.nan, st=st, tone=tone, rk=rk))
    return opn, cls_, tips


def holdings_html(h, raw, names, out, state):
    opn, cls_, tips = holdings_calc(h, raw, names, out, state)
    guide = ('<details class="fold"><summary>如何記錄我的實際買賣？</summary><div class="box" style="margin-top:6px"><ul>'
             '<li>到 GitHub 專案打開 <b>holdings.csv</b>，每買進一檔就新增一列（欄位：stock_id, buy_date, buy_price, shares, sell_date, sell_price, note）。</li>'
             '<li>賣出時在同一列補上 sell_date 與 sell_price，就會移到「已結束的交易」。<b>shares</b>（股數）可留空，留空只顯示百分比。</li>'
             '<li>價格請填你的實際成交價。損益已<b>扣除估算的手續費與證交稅</b>（買 0.1425%、賣 0.4425%，未計券商折讓與股利）。</li>'
             '<li>每週六與每月月報都會用最新收盤重算；這裡只做記錄，不會下單。</li></ul></div></details>')
    if not len(h) or (not opn and not cls_):
        return (f'{HOLD_START}<h2>我的持股損益</h2><div class="box">尚未記錄實際持股。買進後把成交價記在 <b>holdings.csv</b>，這裡就會顯示實際損益、'
                f'是否仍在前 3 名、以及與策略建議的差異。</div>{guide}{HOLD_END}')
    cards = ""
    if opn:
        avg = np.mean([o["net"] for o in opn])
        tot = np.nansum([o["amt"] for o in opn])
        has_amt = any(pd.notna(o["amt"]) for o in opn)
        cost = np.nansum([o["bp"] * o["shares"] for o in opn if pd.notna(o["shares"])])
        cards += (f'<div class="card"><div class="cd">持股平均損益（扣估算成本）</div><div class="sc {_cls(avg)}" style="font-size:28px">{_p(avg)}</div>'
                  f'<div class="cd">{len(opn)} 檔持有中{f" · 未實現 {tot:+,.0f} 元" if has_amt else ""}</div></div>')
        n_out = sum(1 for o in opn if o["tone"] == "exit")
        cards += (f'<div class="card"><div class="cd">與策略建議</div><div class="sc" style="font-size:28px">{len(opn)-n_out} 續抱 / {n_out} 待賣</div>'
                  f'<div class="cd">{"紅燈期間不續抱" if state == 0 else "依最新名單判斷"}</div></div>')
    if cls_:
        wins = np.mean([c["net"] > 0 for c in cls_])
        cards += (f'<div class="card"><div class="cd">已結束的交易（{len(cls_)} 筆）</div><div class="sc {_cls(np.mean([c["net"] for c in cls_]))}" style="font-size:28px">{_p(np.mean([c["net"] for c in cls_]))}</div>'
                  f'<div class="cd">平均每筆 · 勝率 {wins:.0%}</div></div>')
    ncard = cards.count('class="card"')
    cards = f'<div class="picks stat3" style="grid-template-columns:repeat({ncard},1fr);margin-bottom:12px">{cards}</div>'
    rows = ""
    for o in sorted(opn, key=lambda x: -x["net"]):
        amt = f'<br><small>{o["amt"]:+,.0f} 元</small>' if pd.notna(o["amt"]) else ""
        rows += (f'<tr><td class="l"><b>{o["sid"]}</b> {html.escape(str(o["name"]))}</td><td>{o["bd"].strftime("%m/%d") if pd.notna(o["bd"]) else "–"}</td>'
                 f'<td>{o["bp"]:,.2f}</td><td>{o["now"]:,.2f}</td><td class="{_cls(o["net"])}"><b>{_p(o["net"])}</b>{amt}</td>'
                 f'<td>{"–" if pd.isna(o["days"]) else int(o["days"])}</td><td class="l {o["tone"]}"><b>{o["st"]}</b></td></tr>')
    t_open = (f'<div class="tw"><table><tr><th class="l">持有中</th><th>買進日</th><th>成本</th><th>最新價</th><th>損益<br><small>扣估算成本</small></th><th>天數</th><th class="l">策略狀態</th></tr>{rows}</table></div>'
              if opn else "")
    t_closed = ""
    if cls_:
        rr = "".join(f'<tr><td class="l"><b>{c["sid"]}</b> {html.escape(str(c["name"]))}</td><td>{c["bd"].strftime("%Y/%m/%d") if pd.notna(c["bd"]) else "–"} → {c["sd"].strftime("%m/%d")}</td>'
                     f'<td>{c["bp"]:,.2f} → {c["sp"]:,.2f}</td><td class="{_cls(c["net"])}"><b>{_p(c["net"])}</b></td></tr>' for c in sorted(cls_, key=lambda x: x["sd"], reverse=True)[:30])
        t_closed = (f'<details class="fold"><summary>已結束的交易（{len(cls_)} 筆）</summary><div class="tw"><table><tr><th class="l">股票</th><th>日期</th><th>買 → 賣</th><th>損益(扣成本)</th></tr>{rr}</table></div></details>')
    return f'{HOLD_START}<h2>我的持股損益</h2>{cards}{t_open}{t_closed}{guide}{HOLD_END}'


def holdings_patch(index_f: Path, block: str):
    if not index_f.exists():
        return False
    t = index_f.read_text(encoding="utf-8")
    i, j = t.find(HOLD_START), t.find(HOLD_END)
    if i < 0 or j < 0:
        return False
    index_f.write_text(t[:i] + block + t[j + len(HOLD_END):], encoding="utf-8")
    return True


# ───────────────────────── 2. 通知 ─────────────────────────
LAMP = {2: "綠燈（全面站上）", 1: "黃燈（警戒，仍持有）", 0: "紅燈（空手）"}


def prev_state(out: Path, today_date):
    f = out / "regime_history.csv"
    if not f.exists():
        return None, None
    d = pd.read_csv(f)
    d = d[d["date"] < str(today_date)]
    if d.empty:
        return None, None
    return int(d["state"].iloc[-1]), d["date"].iloc[-1]


def write_alert(out: Path, R, tips, top3=None, monthly=False):
    """每次執行都產出 alert.md；若燈號改變或出了新月報，alert_changed.txt = 1（workflow 會據此開 Issue 通知）。"""
    ps, pd_ = R.get("prev_state"), R.get("prev_date")
    changed = ps is not None and ps != R["state"]
    title = None
    lines = [f"## 趨勢燈號 · {R['date'].date()}", f"**{LAMP[R['state']]}**　股池距 120 日線 {R['pool_gap']*100:+.1f}%，大盤 {R['tw_gap']*100:+.1f}%。"]
    if changed:
        arrow = "⚠️ 燈號變化"
        lines.append(f"**{arrow}：{LAMP[ps].split('（')[0]} → {LAMP[R['state']].split('（')[0]}**（上次 {pd_}）。")
        if R["state"] == 0:
            lines.append("兩條趨勢線都跌破 120 日線：依規則下一個交易日全數出場、本月不進場。")
        elif ps == 0:
            lines.append("已有任一條站回 120 日線：依規則可回場，依最新月報名單買進。")
        title = f"燈號變化：{LAMP[ps].split('（')[0]} → {LAMP[R['state']].split('（')[0]}（{R['date'].date()}）"
    if tips:
        lines += ["", "### 我的持股提醒"] + [f"- {t}" for t in tips]
    if monthly and top3 is not None:
        lines += ["", "### 本月前 3 名"] + [f"- {r.stock_id} {r.name}（{r.score:.0f}）" for r in top3.itertuples()]
        title = title or f"新月報出爐（{R['date'].date()}）：{LAMP[R['state']].split('（')[0]}"
    (out / "alert.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "alert_title.txt").write_text(title or "", encoding="utf-8")
    (out / "alert_changed.txt").write_text("1" if (changed or monthly) else "0", encoding="utf-8")
    return changed


# ───────────────────────── 3. 績效權益曲線 ─────────────────────────
def _daily_equity(periods, adj, hold):
    """把每期持股串成逐日報酬；回傳 (原版, 加燈號) 兩條淨值（已扣估算成本，起點 100）。"""
    idx = adj.index
    pr = pd.Series(0.0, index=idx)
    reb = pd.Series(False, index=idx)
    turn = pd.Series(0.0, index=idx)
    prev = set()
    first = None
    for p in periods:
        sids = [r["sid"] for r in p["rows"] if r["sid"] in adj.columns]
        if not sids:
            continue
        a, b = idx.get_loc(p["a"]), idx.get_loc(p["b"])
        if b <= a:
            continue
        path = (adj.iloc[a:b + 1][sids] / adj.iloc[a][sids]).mean(axis=1)
        pr.iloc[a + 1:b + 1] = path.pct_change().fillna(0).values[1:]
        reb.iloc[a] = True
        turn.iloc[a] = len(set(sids) - prev) / max(len(sids), 1)
        prev = set(sids)
        first = a if first is None else first
    if first is None:
        return None
    last = idx.get_loc(periods[-1]["b"])
    pr, reb, turn = pr.iloc[first:last + 1], reb.iloc[first:last + 1], turn.iloc[first:last + 1]
    h = hold.reindex(pr.index).ffill().fillna(1.0)

    def run(e):
        e = e.shift(1).fillna(1.0)
        de = e.diff().fillna(0)
        cost = (-de.clip(upper=0)) * SELL + de.clip(lower=0) * BUY + reb.shift(1).fillna(False) * turn.shift(1).fillna(0) * e * (BUY + SELL)
        return 100 * (1 + pr * e - cost).cumprod()

    return run(pd.Series(1.0, index=pr.index)), run(h.astype(float)), h


def _mdd(s):
    return float((s / s.cummax() - 1).min())


def equity_html(periods, adj, R):
    out = _daily_equity([p for p in periods if p["rows"]], adj, R["hold"])
    if out is None:
        return ""
    base, filt, h = out
    tw = R["tw"].reindex(base.index).ffill()
    tw = 100 * tw / tw.iloc[0]
    w, hgt, pl, pr_, pt, pb = 720, 290, 8, 8, 26, 24
    lo, hi = min(base.min(), filt.min(), tw.min()) * 0.97, max(base.max(), filt.max(), tw.max()) * 1.03
    X = lambda i: pl + i / (len(base) - 1) * (w - pl - pr_)
    Y = lambda v: hgt - pb - (v - lo) / (hi - lo) * (hgt - pt - pb)
    line = lambda s, col, wd, dash="": f'<polyline fill="none" stroke="{col}" stroke-width="{wd}" {dash} stroke-linejoin="round" points="' + " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(s.values)) + '"/>'
    # 紅燈（空手）期間的底色
    shade, i, n = "", 0, len(h)
    hv = h.values
    while i < n:
        if hv[i] == 0:
            j = i
            while j < n and hv[j] == 0:
                j += 1
            shade += f'<rect x="{X(i):.1f}" y="{pt}" width="{max(X(min(j, n-1)) - X(i), 1):.1f}" height="{hgt-pt-pb}" fill="#c0392b" opacity=".09"/>'
            i = j
        else:
            i += 1
    grid = "".join(f'<line x1="{pl}" x2="{w-pr_}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#eadfc6" stroke-width="1"/><text x="{pl+2}" y="{Y(v)-3:.1f}" font-size="10" fill="#a89f88">{v:.0f}</text>'
                   for v in np.linspace(lo, hi, 5)[1:-1])
    # 實際記錄起點
    act = [p for p in periods if p["src"] == "實際記錄" and p["a"] in base.index]
    vline = ""
    if act:
        k = base.index.get_loc(act[0]["a"])
        vline = (f'<line x1="{X(k):.1f}" x2="{X(k):.1f}" y1="{pt}" y2="{hgt-pb}" stroke="#8a6d1f" stroke-dasharray="3 3"/>'
                 f'<text x="{X(k)+4:.1f}" y="{pt+10}" font-size="10.5" fill="#8a6d1f">實際記錄起</text>')
    ends = "".join(f'<text x="{w-pr_-2}" y="{Y(s.iloc[-1])-6:.1f}" font-size="11.5" font-weight="700" fill="{c}" text-anchor="end">{s.iloc[-1]-100:+.0f}%</text>'
                   for s, c in ((base, "#8a6d1f"), (filt, "#1f6fa8")) )
    axis = (f'<text x="{pl}" y="{hgt-6}" font-size="10" fill="#a89f88">{base.index[0].strftime("%Y/%m")}</text>'
            f'<text x="{w-pr_}" y="{hgt-6}" font-size="10" fill="#a89f88" text-anchor="end">{base.index[-1].strftime("%Y/%m")}</text>')
    svg = (f'<svg viewBox="0 0 {w} {hgt}" width="100%" style="display:block">{shade}{grid}{axis}{vline}'
           f'{line(tw, "#9a9384", 1.6, DASH)}{line(base, "#8a6d1f", 2.2)}{line(filt, "#1f6fa8", 2.4)}{ends}</svg>')
    yrs = (base.index[-1] - base.index[0]).days / 365.25

    def card(nm, s, col, note=""):
        cg = (s.iloc[-1] / 100) ** (1 / yrs) - 1 if yrs > 0.3 else np.nan
        return (f'<div class="card"><div class="cd"><span class="dot" style="background:{col}"></span>{nm}</div><div class="sc {_cls(s.iloc[-1]-100)}" style="font-size:26px">{s.iloc[-1]/100-1:+.0%}</div>'
                f'<div class="cd">年化 {_p(cg,0)} · 最大回落 <b class="dn">{_mdd(s):.0%}</b>{note}</div></div>')

    exp = (h.shift(1).fillna(1) > 0).mean()
    cards = (f'<div class="picks stat3" style="grid-template-columns:repeat(3,1fr);margin:12px 0">{card("規則 B 原版（不看燈號）", base, "#8a6d1f")}'
             f'{card("規則 B ＋ 趨勢燈號", filt, "#1f6fa8", f" · 持股時間 {exp:.0%}")}{card("加權指數（買進持有）", tw, "#9a9384")}</div>')
    note = ('<div class="sub">淨值起點 = 100，已扣估算手續費與證交稅（每次換股約 0.6%）；粉紅底色 = 燈號紅燈（空手）期間，以收盤判斷、隔日生效。'
            f'期間 {base.index[0].date()} ~ {base.index[-1].date()}，約 {yrs:.1f} 年，<b>多數為回測模擬</b>，且期間短，只能看相對表現，年化數字僅供參考。</div>')
    return (f'<div class="card" style="padding:12px 14px"><div class="cd" style="margin-bottom:4px"><b>淨值走勢</b>（起點 100）　'
            f'<span class="dot" style="background:#8a6d1f"></span>原版　<span class="dot" style="background:#1f6fa8"></span>加燈號　<span class="dot" style="background:#9a9384"></span>大盤</div>{svg}</div>{cards}{note}')
