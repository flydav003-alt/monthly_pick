# -*- coding: utf-8 -*-
"""補充功能：前瞻績效記錄、K 線連結／一鍵複製下單清單、處置／注意股標記、個股排名歷史。
全部是『顯示用』，不改變選股、燈號、模擬交易的任何規則。"""
import html
import json
import re
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

KLINE = "https://flydav003-alt.github.io/k-line/"
FWD_START, FWD_END = "<!--FWD-->", "<!--/FWD-->"
FLAGS = {}  # {代號: {"kind": "處置"|"注意", "text": 期間或說明}}


# ───────────────────────── 連結／複製 ─────────────────────────
def kl(sid):
    return f"{KLINE}?stock={sid}"


def klink(sid, label=None):
    return f'<a href="{kl(sid)}" target="_blank" rel="noopener" title="在 K 線看盤頁開啟 {sid}" style="color:#1f6fa8;text-decoration:none">{label or "📈"}</a>'


def badge(sid):
    f = FLAGS.get(str(sid))
    if not f:
        return ""
    col = "#8c2a20;background:#fdecea;border:1px solid #f0b9b2" if f["kind"] == "處置" else "#8a4b14;background:#fdf0e4;border:1px solid #efd2b0"
    tip = html.escape(f.get("text", ""))
    return f' <span title="{tip}" style="display:inline-block;color:{col};border-radius:10px;padding:0 7px;font-size:11.5px;font-weight:600">{f["kind"]}股</span>'


def flag_note(sids):
    """買進／持有名單中若有處置或注意股，回傳一段提醒（沒有就空字串）。"""
    hit = [(s, FLAGS[str(s)]) for s in sids if str(s) in FLAGS]
    if not hit:
        return ""
    items = "；".join(f'{s} {f["kind"]}股' + (f'（{html.escape(f["text"])}）' if f.get("text") else "") for s, f in hit)
    return (f'<div class="warn" style="margin-top:8px">⚠ {items}。處置股約每 2 分鐘才撮合一次、可能要預收款，成交價與時間容易和預期不同；'
            '注意股代表近期漲跌或量能異常，下單前請自行評估。（資料來自證交所／櫃買中心公告）</div>')


def copy_btn(lines, label="📋 複製下單清單", uid="cp"):
    """lines: 要複製的純文字行（例如「買進 2330 台積電」）。"""
    if not lines:
        return ""
    txt = json.dumps("\n".join(lines), ensure_ascii=False)
    js = (f"var t={txt};var b=this;function ok(){{b.textContent='✅ 已複製';setTimeout(function(){{b.textContent='{label}'}},1800)}}"
          "if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(t).then(ok,function(){fb()})}else{fb()}"
          "function fb(){var a=document.createElement('textarea');a.value=t;document.body.appendChild(a);a.select();try{document.execCommand('copy');ok()}catch(e){b.textContent='請手動複製'}document.body.removeChild(a)}")
    return (f'<button type="button" onclick="{html.escape(js, quote=True)}" style="border:1px solid #d9cfb8;background:#fffdf8;border-radius:16px;'
            f'padding:4px 14px;font-size:13px;cursor:pointer;color:#6b5a30;margin:6px 8px 0 0">{label}</button>')


# ───────────────────────── 處置／注意股 ─────────────────────────
_URLS = [
    ("處置", "https://openapi.twse.com.tw/v1/announcement/punish"),
    ("注意", "https://openapi.twse.com.tw/v1/announcement/notice"),
    ("處置", "https://www.tpex.org.tw/openapi/v1/tpex_disposal_information"),
    ("注意", "https://www.tpex.org.tw/openapi/v1/tpex_trading_warning_information"),
]
_CODE_KEYS = ("Code", "SecuritiesCompanyCode", "證券代號", "股票代號", "代號")
_PERIOD_RE = re.compile(r"\d{2,3}/\d{1,2}/\d{1,2}\s*[~～-]\s*\d{2,3}/\d{1,2}/\d{1,2}")


def _get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8-sig"))


def _code_of(rec):
    for k in rec:
        if any(c.lower() in k.lower() for c in _CODE_KEYS):
            v = str(rec[k]).strip()
            if re.fullmatch(r"\d{4,6}[A-Z]?", v):
                return v
    for v in rec.values():  # 找不到欄位名時，退而求其次：第一個長得像代號的值
        v = str(v).strip()
        if re.fullmatch(r"\d{4}", v):
            return v
    return None


def fetch_flags(valid_ids, out: Path):
    """抓處置／注意股公告，存成 docs/flags.json。任何失敗都不影響主流程：沿用上次的檔案並標示『資料較舊』。"""
    f = out / "flags.json"
    valid = set(map(str, valid_ids))
    got, errs = {}, []
    for kind, url in _URLS:
        try:
            data = _get(url)
            if isinstance(data, dict):
                data = data.get("data") or data.get("aaData") or []
            for rec in data:
                if not isinstance(rec, dict):
                    continue
                sid = _code_of(rec)
                if sid not in valid:
                    continue
                m = next((_PERIOD_RE.search(str(v)) for v in rec.values() if _PERIOD_RE.search(str(v))), None)
                text = ("處置期間 " + m.group(0)) if (m and kind == "處置") else ""
                if sid not in got or kind == "處置":  # 同時處置＋注意時以處置為主
                    got[sid] = dict(kind=kind, text=text)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{kind}:{type(e).__name__}")
    ok = len(errs) < len(_URLS)  # 至少一個來源成功
    today = pd.Timestamp.now(tz="Asia/Taipei").strftime("%Y-%m-%d")
    if ok:
        f.write_text(json.dumps(dict(date=today, errs=errs, flags=got), ensure_ascii=False), encoding="utf-8")
        FLAGS.clear()
        FLAGS.update(got)
        return f"處置／注意股：{len(got)} 檔在名單內（{today}）" + (f"；部分來源失敗 {errs}" if errs else "")
    load_flags(out)
    return f"處置／注意股來源全部失敗 {errs}，沿用上次資料"


def load_flags(out: Path):
    f = out / "flags.json"
    FLAGS.clear()
    if f.exists():
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if (pd.Timestamp.now(tz="Asia/Taipei").tz_localize(None) - pd.Timestamp(d["date"])).days <= 7:  # 超過 7 天的舊公告不再顯示，免得誤導
                FLAGS.update(d["flags"])
        except Exception:  # noqa: BLE001
            pass


# ───────────────────────── 前瞻績效單獨記錄 ─────────────────────────
def forward_update(out: Path, ser: dict, light):
    """ser: {'strat','orig','tw'} 逐日淨值（Series）。只往後追加『凍結日之後』的逐日報酬，已寫入的列永不改動。"""
    lf, sf = out / "forward_log.csv", out / "forward_start.txt"
    last = ser["strat"].index[-1]
    if not sf.exists():
        sf.write_text(str(last.date()), encoding="utf-8")
    start = pd.Timestamp(sf.read_text(encoding="utf-8").strip())
    cols = ["date", "r_strat", "r_w442", "r_orig", "r_tw", "light"]
    old = pd.read_csv(lf, parse_dates=["date"]) if lf.exists() else pd.DataFrame(columns=cols)
    if "r_w442" not in old.columns:  # 舊格式（名單會被月中重跑改動）：依起算日一次性重建
        old = pd.DataFrame(columns=cols)
    since = old["date"].max() if len(old) else start
    rets = pd.DataFrame({k: v.pct_change() for k, v in ser.items()})
    new = rets[rets.index > since].dropna()
    if len(new):
        add = pd.DataFrame(dict(date=new.index, r_strat=new["strat"].values, r_w442=new["w442"].values, r_orig=new["orig"].values, r_tw=new["tw"].values,
                                light=[int(light.get(d, 1) > 0) if hasattr(light, "get") else 1 for d in new.index]))
        old = pd.concat([old, add], ignore_index=True) if len(old) else add
        old.to_csv(lf, index=False, float_format="%.6f")
    return start


def forward_html(out: Path):
    sf, lf = out / "forward_start.txt", out / "forward_log.csv"
    head = f'{FWD_START}<h2>前瞻績效（從上線日起單獨記錄）</h2>'
    if not sf.exists():
        return head + '<div class="box">尚未開始記錄。下次 Actions 執行後會寫下起算日，之後每個交易日自動追加，<b>已寫入的紀錄不會因名單或規則調整而被改寫</b>。</div>' + FWD_END
    start = pd.Timestamp(sf.read_text(encoding="utf-8").strip())
    d = pd.read_csv(lf, parse_dates=["date"]) if lf.exists() else pd.DataFrame()
    if len(d) < 1:
        return head + f'<div class="box">起算日 <b>{start.date()}</b>（收盤）。從下一個交易日開始累積，目前還沒有資料。這裡的紀錄一旦寫入就不再更動，是日後判斷「策略在沒看過的資料上表現如何」唯一乾淨的依據。</div>' + FWD_END
    cum = lambda c: float((1 + d[c]).prod() - 1)
    eq = (1 + d["r_strat"]).cumprod()
    mdd = float((eq / eq.cummax().clip(lower=1) - 1).min())
    cls = lambda v: "up" if v > 0 else ("dn" if v < 0 else "")
    n = len(d)
    s, o, t = cum("r_strat"), cum("r_orig"), cum("r_tw")
    red = int((d["light"] == 0).sum())
    if n < 126:
        warn = f'樣本才 {n} 個交易日（約 {n/21:.1f} 個月），<b>至少累積 6 個月以上才有參考價值</b>，短期漲跌多半是運氣。'
    else:
        warn = f'已累積 {n} 個交易日。與回測比較時請記得：回測名單是事後挑選，合理預期本來就比回測低很多。'
    w, h = 340, 110
    lo, hi = min(eq.min(), 1) * 0.98, max(eq.max(), 1) * 1.02
    X = lambda i: 4 + i / max(n - 1, 1) * (w - 8)
    Y = lambda v: h - 14 - (v - lo) / ((hi - lo) or 1) * (h - 24)
    svg = (f'<svg viewBox="0 0 {w} {h}" width="100%" style="display:block;margin-top:6px;max-width:520px"><polyline fill="none" stroke="#1f6fa8" stroke-width="2" points="'
           + " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(eq.values)) + f'"/><line x1="4" x2="{w-4}" y1="{Y(1):.1f}" y2="{Y(1):.1f}" stroke="#d9cfb8" stroke-dasharray="3 3"/>'
           f'<text x="4" y="{h-2}" font-size="10" fill="#a89f88">{start.strftime("%Y/%m/%d")}</text><text x="{w-4}" y="{h-2}" font-size="10" fill="#a89f88" text-anchor="end">{d["date"].iloc[-1].strftime("%Y/%m/%d")}</text></svg>')
    card = lambda lab, v, sub="": f'<div class="card"><div class="cd">{lab}</div><div class="sc {cls(v)}" style="font-size:26px">{v*100:+.1f}%</div><div class="cd">{sub}</div></div>'
    return (head + f'<div class="picks" style="grid-template-columns:repeat(auto-fit,minmax(170px,1fr))">{card("策略（規則 B＋燈號）", s, f"自 {start.date()} 起 {n} 個交易日")}'
            f'{card("40/40/20 配重＋燈號", cum("r_w442") if "r_w442" in d else 0.0, "第1、2名各40%，第3名20%")}{card("規則 B 原版（不看燈號）", o)}{card("加權指數", t)}'
            f'<div class="card"><div class="cd">策略最大回落</div><div class="sc dn" style="font-size:26px">{mdd*100:.1f}%</div><div class="cd">紅燈空手 {red} 天</div></div></div>'
            f'<div class="card" style="margin-top:10px;padding:10px 14px"><div class="cd"><span class="dot" style="background:#1f6fa8"></span>策略淨值（起點 1.00）</div>{svg}</div>'
            f'<div class="sub" style="margin-top:6px">{warn}這是<b>起算日之後</b>的逐日記錄（扣估算成本），與上方「績效走勢」的回測段分開；列在 forward_log.csv，只增不改。</div>' + FWD_END)


# ───────────────────────── 個股排名歷史 ─────────────────────────
def rank_history(P, adj, last, WEIGHTS, n_months=24, top=15):
    """重算過去每月 11 日後訊號日的完整排名，回傳 DataFrame(date, stock_id, rank, score)；只取各月前 top 名。"""
    tot = sum(WEIGHTS.values())
    cur_m = pd.Timestamp(last).to_period("M")
    first = {}
    for d in sorted(P["date"].unique()):
        d = pd.Timestamp(d)
        m = d.to_period("M")
        if m < cur_m and d.day >= 11:
            first.setdefault(m, d)
    idx = adj.index
    rows = []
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
        g = g.sort_values("score", ascending=False).head(top)
        for i, r in enumerate(g.itertuples(), 1):
            rows.append((d.strftime("%Y-%m"), r.stock_id, i, float(r.score)))
    return pd.DataFrame(rows, columns=["ym", "stock_id", "rank", "score"])


def rank_html(hist, L, names, last):
    """目前前 10 名在過去 12 個月（含本月）的名次走勢。格子：名次（≤3 紅底=選入、≤15 淺色、否則『–』=前 15 名外）。"""
    cur = L.head(10)[["stock_id", "rank", "score"]].copy()
    ym_now = pd.Timestamp(last).strftime("%Y-%m")
    now = pd.DataFrame(dict(ym=ym_now, stock_id=cur["stock_id"], rank=cur["rank"].astype(int), score=cur["score"].astype(float)))
    allh = pd.concat([hist[hist["ym"] != ym_now], now], ignore_index=True) if len(hist) else now
    months = sorted(allh["ym"].unique())[-24:]
    piv = allh.pivot_table(index="stock_id", columns="ym", values="rank", aggfunc="first")
    if len(months) < 2:
        return ""
    cp = "padding:5px 2px;min-width:26px;font-size:12px;text-align:center"
    th = "".join(f'<th style="{cp}">{int(m[5:])}<br><small style="color:#a89f88;font-weight:400">{m[2:4] if (m[5:] == "01" or i == 0) else "&nbsp;"}</small></th>' for i, m in enumerate(months))
    trs = ""
    for r in cur.itertuples():
        tds = ""
        for m in months:
            v = piv.loc[r.stock_id, m] if (r.stock_id in piv.index and m in piv.columns) else np.nan
            if pd.isna(v):
                tds += f'<td style="{cp};color:#c4bba3">–</td>'
            else:
                v = int(v)
                bg = "#f6d9d4;font-weight:700" if v <= 3 else ("#fbeee0" if v <= 10 else "#f4f0e6")
                tds += f'<td style="{cp};background:{bg}">{v}</td>'
        trs += f'<tr><td class="l" style="position:sticky;left:0;background:#fffdf8;white-space:nowrap;padding:5px 8px;z-index:1"><b>{r.stock_id}</b> {html.escape(str(names.get(r.stock_id, "")))}{badge(r.stock_id)} {klink(r.stock_id)}</td>{tds}</tr>'
    return (f'<h2>個股排名歷史（現在前 10 名，過去 24 個月）</h2><div class="tw"><table><tr><th class="l" style="position:sticky;left:0;background:#f4ecda;z-index:2">股票</th>{th}</tr>{trs}</table></div>'
            '<div class="sub" style="margin-top:6px">數字是該月訊號日的名次（上排為月份、下排小字為年份，手機可左右滑動）；紅底＝當月前 3 名（會被選入）、「–」＝當月不在前 15 名。'
            '一直待在前段的股票，代表營收與動能是持續而不是一次性的；剛從「–」衝進前 3 的，通常是單月營收暴增，較容易反轉。'
            '過去月份是用現在的名單與資料重算，僅供參考。</div>')
