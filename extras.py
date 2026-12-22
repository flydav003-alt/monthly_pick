"""月報的附加功能：持股損益追蹤、燈號轉換通知、績效權益曲線。"""
import html
import json
from pathlib import Path

import numpy as np
import pandas as pd

import fx
import swap_rule as sw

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
    off = sw.official(sw.load_hist(out / "picks_history.csv"))
    names_in = set(off[2]["stock_id"]) if off else set()
    sold = off[3] if off else {}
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
        elif sid in names_in:
            st, tone = "在目前名單 → 續抱", "keep"
        elif sid in sold:
            st, tone = f"已觸發換股（{sold[sid]}）→ 下一個交易日賣出", "exit"
        else:
            st, tone = "不在目前名單 → 賣出", "exit"
        if state == 0 or tone == "exit":
            tips.append(f"{sid} {names.get(sid, '')}：{st}（損益 {net*100:+.1f}%）")
        opn.append(dict(sid=sid, name=names.get(sid, ""), bd=r.buy_date, bp=r.buy_price, now=now, gross=now / r.buy_price - 1, net=net,
                        amt=amt, shares=r.shares, days=(last_d - r.buy_date).days if pd.notna(r.buy_date) else np.nan, st=st, tone=tone, rk=rk))
    return opn, cls_, tips


def holdings_html(h, raw, names, out, state):
    opn, cls_, tips = holdings_calc(h, raw, names, out, state)
    if not len(h) or (not opn and not cls_):
        return f'{HOLD_START}{HOLD_END}'  # 沒有手動記錄就不顯示；策略模擬持倉已自動追蹤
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
    return f'{HOLD_START}<h2>我的持股損益</h2>{cards}{t_open}{t_closed}{HOLD_END}'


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


def write_alert(out: Path, R, tips, top3=None, monthly=False, events=None, mon=None, swaps=None):
    """每次執行都產出 alert.md；若燈號改變或出了新月報，alert_changed.txt = 1（workflow 會據此開 Issue 通知）。"""
    ps, pd_ = R.get("prev_state"), R.get("prev_date")
    changed = ps is not None and ps != R["state"]
    title = None
    pend_ = R.get("pending", 0) if R["state"] > 0 else 0
    lamp_now = LAMP[R["state"]].split("（")[0] + "（站回確認中，仍空手）" if pend_ else LAMP[R["state"]]
    lines = [f"## 趨勢燈號 · {R['date'].date()}", f"**{lamp_now}**　股池距 120 日線 {R['pool_gap']*100:+.1f}%，大盤 {R['tw_gap']*100:+.1f}%。"]
    if changed:
        arrow = "⚠️ 燈號變化"
        lines.append(f"**{arrow}：{LAMP[ps].split('（')[0]} → {LAMP[R['state']].split('（')[0]}**（上次 {pd_}）。")
        if R["state"] == 0:
            lines.append("兩條趨勢線都跌破 120 日線：依規則下一個交易日全數出場、本月不進場。")
        elif ps == 0:
            if R.get("pending", 0):
                lines.append(f"已有任一條站回 120 日線，但需連續 {R.get('confirm', 2)} 個交易日站穩才回場（目前第 {R['pending']} 天），確認前仍空手。")
            else:
                lines.append("已有任一條站回 120 日線並確認完成：依規則回場，依目前名單買進。")
        title = f"燈號變化：{LAMP[ps].split('（')[0]} → {LAMP[R['state']].split('（')[0]}（{R['date'].date()}）"
    if R.get("pending", 0) and R["state"] > 0 and not changed:
        lines.append(f"⏳ 進場確認中：已站回 120 日線第 {R['pending']}/{R.get('confirm', 2)} 天，確認前仍空手。")
    swl = []
    for s_ in swaps or []:
        a_ = "、".join(f"{c} {n}（{w}）" for c, n, w in s_["out"])
        b_ = "、".join(f"{c} {n}" for c, n in s_["in_"])
        swl.append(f"{s_['date']} 訊號：賣出 {a_} → 買進 {b_}" + ("（事後補記）" if s_["late"] else ""))
    if swl:
        lines += ["", "### 換股訊號（下一個交易日操作）"] + [f"- {x}" for x in swl]
        if R["state"] == 0 or pend_:
            lines.append("目前空手（紅燈或進場確認期）：只更新名單，不用下單。")
        title = title or f"換股訊號（{R['date'].date()}）：" + "、".join(f"賣{c}{n}" for s_ in swaps for c, n, _ in s_["out"])
    if tips:
        lines += ["", "### 我的持股提醒"] + [f"- {t}" for t in tips]
    new_ev = False
    if events:
        key = ";".join(sorted(f"{k}|{t['sid']}|{(t['entry_date'] if k == '買進' else t['exit_date']).date()}" for k, t in events))
        kf = out / "auto_alerted.txt"
        new_ev = not (kf.exists() and kf.read_text(encoding="utf-8") == key)
        kf.write_text(key, encoding="utf-8")
        lines += ["", "### 策略模擬進出場（請於下一個交易日開盤依此下單）"] + [
            f"- {k} {t['sid']} {t['name']} @ {t['entry_px'] if k == '買進' else t['exit_px']:,.2f}（{t['reason_in'] if k == '買進' else t['reason_out']}）" for k, t in events]
        if new_ev:
            title = title or "模擬進出場：" + "、".join(f"{k}{t['sid']}{t['name']}" for k, t in events)
    mon_new = False
    if mon and mon.get("level") is not None:
        mf = out / "mon_level.txt"
        old = int(mf.read_text(encoding="utf-8") or 0) if mf.exists() else 0
        mon_new = mon["level"] > old
        mf.write_text(str(mon["level"]), encoding="utf-8")
        if mon["level"] >= 1:
            lines += ["", f"### 實盤追蹤：{mon['label']}"] + [f"- {n}：{v}（{r}）" for n, v, r, l in mon.get("checks", []) if l >= 1]
            if mon_new:
                title = title or f"實盤追蹤：{mon['label']}"
    sdays = stale_days(R["date"])
    if sdays > 4:
        lines += ["", f"### ⚠ 資料過期：價格資料只到 {R['date'].date()}，已 {sdays} 天未更新，請檢查 Actions。"]
    if monthly and top3 is not None:
        lines += ["", "### 目前名單"] + [f"- {r.stock_id} {r.name}（{r.score:.0f}）" for r in top3.itertuples()]
        title = title or f"本月月選股出爐（{R['date'].date()}）：{LAMP[R['state']].split('（')[0]}"
    (out / "alert.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "alert_title.txt").write_text(title or "", encoding="utf-8")
    flag = changed or monthly or new_ev or mon_new or bool(swl)
    (out / "alert_changed.txt").write_text("1" if flag else "0", encoding="utf-8")
    import json as _j
    nm = lambda s: LAMP[s].split("（")[0]
    (out / "alert.json").write_text(_j.dumps(dict(
        title=title or "", date=str(R["date"].date()), state=R["state"], state_name=lamp_now, pool_gap=R["pool_gap"], tw_gap=R["tw_gap"],
        changed=bool(changed), pending=int(R.get('pending', 0)) if R['state'] > 0 else 0, confirm=int(R.get('confirm', 2)), prev_name=nm(ps) if ps is not None else "", tips=list(tips or []), swaps=swl,
        events=[dict(kind=k, sid=t["sid"], name=t["name"], px=(t["entry_px"] if k == "買進" else t["exit_px"]), why=(t["reason_in"] if k == "買進" else t["reason_out"])) for k, t in (events or [])],
        top3=[dict(sid=r.stock_id, name=r.name, score=float(r.score)) for r in top3.itertuples()] if (monthly and top3 is not None) else [],
        monitor=dict(level=(mon or {}).get("level", 0), label=(mon or {}).get("label", ""), checks=[dict(n=n, v=v, rule=r, l=l) for n, v, r, l in (mon or {}).get("checks", [])]),
        stale_days=sdays), ensure_ascii=False), encoding="utf-8")
    return changed


# ───────────────────────── 3. 績效權益曲線 ─────────────────────────
def _daily_equity(periods, adj, hold, weights=None):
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
        rel = adj.iloc[a:b + 1][sids] / adj.iloc[a][sids]
        if weights is None:
            path = rel.mean(axis=1)
        else:  # 依名次配重（rows 已按名次排列）
            w = np.array(weights[:len(sids)], dtype=float)
            path = (rel.ffill() * (w / w.sum())).sum(axis=1)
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


_EQ_JS = r"""
(function(){
var D=__JSON__, root=document.getElementById('__ID__');
if(!root||!D.d.length)return;
var W=720,H=310,pl=8,pr=10,pt=16,pb=24,N=D.d.length,i0=0,i1=N-1,S=D.s,K=S.length,vis=[];for(var z=0;z<K;z++)vis.push(1);
var svg=root.querySelector('svg.eqmain'),dd=root.querySelector('svg.eqdd'),tip=root.querySelector('.eqtip'),cards=root.querySelector('.eqcards'),info=root.querySelector('.eqinfo');
var NS='http://www.w3.org/2000/svg',drag=null;
function up(v){return v>=0?'#c0392b':'#2e7d32'}
function pc(v,d){return (v>=0?'+':'')+(v*100).toFixed(d||0)+'%'}
function X(i){return pl+(i-i0)/Math.max(i1-i0,1)*(W-pl-pr)}
function stat(k){var b=S[k][i0],mx=100,dd=0,v;for(var i=i0;i<=i1;i++){v=S[k][i]/b*100;if(v>mx)mx=v;if(v/mx-1<dd)dd=v/mx-1}
 var tot=S[k][i1]/b-1,yrs=(i1-i0)/252,ann=yrs>0.3?Math.pow(1+tot,1/yrs)-1:null;return {tot:tot,ann:ann,dd:dd}}
function draw(){
 var lo=1e9,hi=-1e9,k,i,v,html='';
 for(k=0;k<K;k++){if(!vis[k])continue;var b=S[k][i0];for(i=i0;i<=i1;i++){v=S[k][i]/b*100;if(v<lo)lo=v;if(v>hi)hi=v}}
 if(lo>hi){lo=90;hi=110}
 lo=lo*0.97;hi=hi*1.03;
 function Y(v){return H-pb-(v-lo)/(hi-lo)*(H-pt-pb)}
 var j=i0;while(j<=i1){if(D.h[j]==0){var e=j;while(e<=i1&&D.h[e]==0)e++;html+='<rect x="'+X(j).toFixed(1)+'" y="'+pt+'" width="'+Math.max(X(Math.min(e,i1))-X(j),1).toFixed(1)+'" height="'+(H-pt-pb)+'" fill="#c0392b" opacity=".09"/>';j=e}else j++}
 for(var g=1;g<4;g++){var gv=lo+(hi-lo)*g/4;html+='<line x1="'+pl+'" x2="'+(W-pr)+'" y1="'+Y(gv).toFixed(1)+'" y2="'+Y(gv).toFixed(1)+'" stroke="#eadfc6"/><text x="'+(pl+2)+'" y="'+(Y(gv)-3).toFixed(1)+'" font-size="10" fill="#a89f88">'+gv.toFixed(0)+'</text>'}
 var n=i1-i0,lastKey='';
 for(i=i0;i<=i1;i++){var dt=D.d[i],key=n>400?dt.slice(0,4):dt.slice(0,7);if(key!==lastKey){lastKey=key;if(i>i0+2||i===i0){html+='<line x1="'+X(i).toFixed(1)+'" x2="'+X(i).toFixed(1)+'" y1="'+(H-pb)+'" y2="'+(H-pb+4)+'" stroke="#c9bd9f"/><text x="'+(X(i)+2).toFixed(1)+'" y="'+(H-8)+'" font-size="10" fill="#a89f88">'+(n>400?dt.slice(0,4):dt.slice(2,7).replace('-','/'))+'</text>'}}}
 var step=Math.max(1,Math.floor((i1-i0)/900));
 for(k=K-1;k>=0;k--){if(!vis[k])continue;var b2=S[k][i0],pts=[];for(i=i0;i<=i1;i+=step)pts.push(X(i).toFixed(1)+','+Y(S[k][i]/b2*100).toFixed(1));
  var last=S[k][i1]/b2*100;if((i1-i0)%step)pts.push(X(i1).toFixed(1)+','+Y(last).toFixed(1));
  html+='<polyline fill="none" stroke="'+D.c[k]+'" stroke-width="'+D.w[k]+'" '+(D.dash[k]?'stroke-dasharray="4 3" ':'')+'stroke-linejoin="round" points="'+pts.join(' ')+'"/>'}
 var mk='';for(i=i0+1;i<=i1&&vis[1];i++){if(D.h[i]!==D.h[i-1]){var mx=X(i),my=Y(S[1][i]/S[1][i0]*100);
  mk+=D.h[i]==0?'<path d="M'+(mx-5)+','+(my-12)+' L'+(mx+5)+','+(my-12)+' L'+mx+','+(my-4)+' Z" fill="#2e7d32"><title>'+D.d[i]+' 出場（紅燈）</title></path>':'<path d="M'+mx+','+(my+4)+' L'+(mx-5)+','+(my+12)+' L'+(mx+5)+','+(my+12)+' Z" fill="#c0392b"><title>'+D.d[i]+' 進場（站回確認）</title></path>'}}
 html+=mk;
 svg.innerHTML=html+'<rect id="eqsel" y="'+pt+'" height="'+(H-pt-pb)+'" fill="#1f6fa8" opacity=".15" style="display:none"/><line id="eqcur" y1="'+pt+'" y2="'+(H-pb)+'" stroke="#8a8473" stroke-dasharray="2 2" style="display:none"/>';
 var DH=70,dmin=0,dl=[];for(k=0;k<K;k++){var b3=S[k][i0],mx3=100,arr=[];for(i=i0;i<=i1;i++){v=S[k][i]/b3*100;if(v>mx3)mx3=v;var q=v/mx3-1;arr.push(q);if(q<dmin)dmin=q}dl.push(arr)}
 dmin=Math.min(dmin*1.08,-0.05);function YD(q){return 10+(q/dmin)*DH}
 var dh='<line x1="'+pl+'" x2="'+(W-pr)+'" y1="10" y2="10" stroke="#c9bd9f"/>';
 for(var gq=-0.1;gq>dmin;gq-=0.1){dh+='<line x1="'+pl+'" x2="'+(W-pr)+'" y1="'+YD(gq).toFixed(1)+'" y2="'+YD(gq).toFixed(1)+'" stroke="#eadfc6"/><text x="'+(pl+2)+'" y="'+(YD(gq)-2).toFixed(1)+'" font-size="10" fill="#a89f88">'+(gq*100).toFixed(0)+'%</text>'}
 var ap=[];for(i=0;i<=i1-i0;i+=step)ap.push(X(i0+i).toFixed(1)+','+YD(dl[1][i]).toFixed(1));
 if(vis[1])dh+='<polygon fill="#1f6fa8" opacity=".12" points="'+X(i0).toFixed(1)+',10 '+ap.join(' ')+' '+X(i1).toFixed(1)+','+YD(dl[1][i1-i0]).toFixed(1)+' '+X(i1).toFixed(1)+',10"/>';
 for(k=K-1;k>=0;k--){if(!vis[k])continue;var dp=[];for(i=0;i<=i1-i0;i+=step)dp.push(X(i0+i).toFixed(1)+','+YD(dl[k][i]).toFixed(1));dp.push(X(i1).toFixed(1)+','+YD(dl[k][i1-i0]).toFixed(1));
  dh+='<polyline fill="none" stroke="'+D.c[k]+'" stroke-width="'+(k==1?2:1.2)+'" '+(D.dash[k]?'stroke-dasharray="4 3" ':'')+'points="'+dp.join(' ')+'"/>'}
 dd.innerHTML=dh;
 var ch='';for(k=0;k<K;k++){var st=stat(k);ch+='<div class="card" style="'+(vis[k]?'':'opacity:.35')+'"><div class="cd"><span class="dot" style="background:'+D.c[k]+'"></span>'+D.n[k]+'</div><div class="sc" style="font-size:25px;color:'+up(st.tot)+'">'+pc(st.tot)+'</div><div class="cd">'+(st.ann===null?'區間太短不算年化':'年化 '+pc(st.ann))+' · 最大回落 <b style="color:#2e7d32">'+(st.dd*100).toFixed(0)+'%</b></div></div>'}
 cards.innerHTML=ch;
 info.innerHTML='檢視區間 <b>'+D.d[i0]+' ~ '+D.d[i1]+'</b>（約 '+((i1-i0)/252).toFixed(1)+' 年，共 '+(i1-i0+1)+' 個交易日）；圖中淨值已重設為區間起點 = 100。'
}
function idxAt(ev){var r=svg.getBoundingClientRect(),x=(ev.clientX-r.left)/r.width*W;var i=Math.round(i0+(x-pl)/(W-pl-pr)*(i1-i0));return Math.max(i0,Math.min(i1,i))}
svg.addEventListener('pointerdown',function(ev){drag={a:idxAt(ev),b:idxAt(ev)};svg.setPointerCapture(ev.pointerId);tip.style.display='none'});
svg.addEventListener('pointermove',function(ev){var i=idxAt(ev),cur=svg.querySelector('#eqcur'),sel=svg.querySelector('#eqsel');
 if(drag){drag.b=i;var x0=X(Math.min(drag.a,drag.b)),x1=X(Math.max(drag.a,drag.b));sel.style.display='';sel.setAttribute('x',x0);sel.setAttribute('width',Math.max(x1-x0,1));return}
 cur.style.display='';cur.setAttribute('x1',X(i));cur.setAttribute('x2',X(i));
 var t='<b>'+D.d[i]+'</b>'+(D.h[i]==0?' <span style="color:#c0392b">紅燈空手</span>':'');for(var k=0;k<K;k++){if(!vis[k])continue;t+='<br><span style="color:'+D.c[k]+'">●</span> '+D.n[k]+' '+(S[k][i]/S[k][i0]*100).toFixed(1)}
 tip.innerHTML=t;tip.style.display='block';var r=svg.getBoundingClientRect(),zm=parseFloat((document.querySelector('.wrap')||{style:{}}).style.zoom)||1,px=(X(i)/W)*r.width/zm;tip.style.left=(px>r.width/zm*0.6?px-tip.offsetWidth-10:px+10)+'px'});
svg.addEventListener('pointerleave',function(){tip.style.display='none';var c=svg.querySelector('#eqcur');if(c)c.style.display='none'});
svg.addEventListener('pointerup',function(){if(!drag)return;var a=Math.min(drag.a,drag.b),b=Math.max(drag.a,drag.b);drag=null;if(b-a>=5){i0=a;i1=b}draw()});
root.zoomTo=function(ym){var a=-1,b=-1;for(var q=0;q<N;q++){if(D.d[q].slice(0,7)===ym){if(a<0)a=q;b=q}}if(a<0)return;i0=Math.max(a-3,0);i1=Math.min(b+3,N-1);draw();root.scrollIntoView({behavior:'smooth',block:'start'})};
function setBack(days){i1=N-1;i0=days?Math.max(0,N-1-days):0;draw()}
var btns=root.querySelectorAll('button[data-d]');for(var q=0;q<btns.length;q++)btns[q].addEventListener('click',function(){setBack(+this.getAttribute('data-d'))});
var lg=root.querySelectorAll('.eqleg button');function paintLg(){for(var q=0;q<lg.length;q++){var k=+lg[q].getAttribute('data-k');lg[q].style.opacity=vis[k]?1:.4;lg[q].style.textDecoration=vis[k]?'none':'line-through'}}
for(var q2=0;q2<lg.length;q2++)lg[q2].addEventListener('click',function(){var k=+this.getAttribute('data-k');vis[k]=vis[k]?0:1;paintLg();draw()});
paintLg();draw();
})();
"""


def month_diff_html(periods, names, n=15):
    """名單異動：最近 n 次月選股／換股，誰新進、誰續留、誰退出。"""
    ps = [p for p in periods if p["rows"]]
    if len(ps) < 2:
        return ""
    rows, chg = "", []
    last12 = ps[-1]["sig"] - pd.DateOffset(months=12)
    yr = [i for i in range(1, len(ps)) if ps[i]["sig"] > last12]
    n_swap = sum(1 for i in yr if ps[i]["sig"] in sw.SWAPS)
    n_new = sum(len({r["sid"] for r in ps[i]["rows"]} - {r["sid"] for r in ps[i - 1]["rows"]}) for i in yr)
    for i in range(len(ps) - 1, max(len(ps) - 1 - n, 0), -1):
        cur = [r["sid"] for r in ps[i]["rows"]]
        prv = [r["sid"] for r in ps[i - 1]["rows"]]
        nm = lambda s: f'{s} {names.get(s, "")}'
        chips = "".join(
            f'<span class="chip {"keep" if s in prv else "new"}">{nm(s)}<b>{"續留" if s in prv else "新進"}</b></span>' for s in cur)
        out = "".join(f'<span class="chip gone">{nm(s)}<b>退出</b></span>' for s in prv if s not in cur) or '<span class="sub">—</span>'
        k = len([s for s in cur if s not in prv])
        chg.append(k)
        s_ = sw.SWAPS.get(ps[i]["sig"])
        kind = ("<b>換股</b><br><small>" + html.escape("、".join(f"{a} {b}" for a, b in s_["why"].items())) + ("（事後補記）" if s_["late"] else "") + "</small>") if s_ else "月選股"
        rows += (f'<tr><td class="l">{ps[i]["sig"].strftime("%Y-%m-%d")}{"<small>（本期）</small>" if ps[i]["open"] else ""}</td><td class="l">{kind}</td>'
                 f'<td class="l">{chips}</td><td class="l">{out}</td><td>{k}／{len(cur)}</td></tr>')
    css = ('<style>.chip{display:inline-block;border-radius:12px;padding:2px 9px;margin:2px 4px 2px 0;font-size:12.5px;border:1px solid #eadfc6;background:#fffdf8}'
           '.chip b{font-size:10.5px;margin-left:5px;font-weight:600}.chip.new{border-color:#e6b8b0;background:#fbeeeb}.chip.new b{color:#c0392b}'
           '.chip.keep b{color:#8a8473}.chip.gone{background:#f1efe8;color:#8a8473;text-decoration:line-through}.chip.gone b{text-decoration:none}</style>')
    return (f'<h3 class="h3" style="margin-top:16px">名單異動紀錄</h3>{css}<div class="sub" style="margin-bottom:6px">近 12 個月：換股觸發 <b>{n_swap}</b> 次，含月選股共換進 <b>{n_new}</b> 檔次。換得越多，手續費與滑價越吃績效。下表為最近 {len(chg)} 次。</div>'
            f'<div style="overflow-x:auto"><table><tr><th class="l">訊號日</th><th class="l">類型／原因</th><th class="l">當期名單</th><th class="l">退出名單</th><th>新進／持股</th></tr>{rows}</table></div>')


def monthly_heat_html(eq, h, uid):
    """月報酬熱力圖（規則 B＋燈號版）。紅=漲、綠=跌；點格子會讓上方走勢圖放大到那個月。"""
    m = eq.resample("ME").last()
    mret = m.pct_change()
    mret.iloc[0] = m.iloc[0] / eq.iloc[0] - 1
    red = (h.reindex(eq.index).fillna(1) == 0).groupby([eq.index.year, eq.index.month]).mean()
    yrs = sorted(set(mret.index.year))
    head = "".join(f"<th>{i}月</th>" for i in range(1, 13)) + "<th>全年</th>"
    rows = ""
    for y in yrs:
        tds, yy = "", 1.0
        for mth in range(1, 13):
            s = mret[(mret.index.year == y) & (mret.index.month == mth)]
            if not len(s) or pd.isna(s.iloc[0]):
                tds += '<td class="hm0"></td>'
                continue
            v = float(s.iloc[0]); yy *= 1 + v
            a = min(abs(v) / 0.30, 1.0) * 0.85 + 0.08
            col = f"rgba(192,57,43,{a:.2f})" if v >= 0 else f"rgba(46,125,50,{a:.2f})"
            flag = "<i>空</i>" if red.get((y, mth), 0) >= 0.5 else ""
            tds += f'<td class="hm" style="background:{col}" onclick="document.getElementById(\'{uid}\').zoomTo(\'{y}-{mth:02d}\')" title="{y}-{mth:02d}：{v:+.1%}">{v*100:+.0f}%{flag}</td>'
        tcol = "#c0392b" if yy - 1 >= 0 else "#2e7d32"
        rows += f'<tr><th>{y}</th>{tds}<td class="hy" style="color:{tcol}">{(yy-1)*100:+.0f}%</td></tr>'
    css = ('<style>.hmt{border-collapse:separate;border-spacing:2px;width:100%;font-size:12px;text-align:center}.hmt th{color:#8a8473;font-weight:500;padding:2px 4px}'
           '.hm{color:#2b2a24;cursor:pointer;border-radius:4px;padding:6px 2px;white-space:nowrap}.hm i{display:block;font-size:9.5px;font-style:normal;opacity:.75}'
           '.hm0{background:#f3ecdc;border-radius:4px}.hy{font-weight:700;padding:0 6px}</style>')
    return (f'<h3 class="h3" style="margin-top:16px">月報酬熱力圖（現行策略＋燈號）</h3>{css}<div style="overflow-x:auto"><table class="hmt"><tr><th></th>{head}</tr>{rows}</table></div>'
            f'<div class="sub">紅＝當月賺、綠＝當月賠，顏色越深幅度越大；「空」代表該月一半以上時間是紅燈空手。<b>點任一格，上面的走勢圖會放大到那個月</b>。</div>')


def equity_html(periods, adj, R, old_periods=None):
    out = _daily_equity([p for p in periods if p["rows"]], adj, R["hold"])
    if out is None:
        return ""
    base, filt, h = out
    tw = R["tw"].reindex(base.index).ffill().bfill()
    if len(base) < 30:
        return ""
    pool = R["pool"].reindex(base.index).ffill().bfill()
    pool = pool / pool.iloc[0] * 100
    data = dict(
        d=[x.strftime("%Y-%m-%d") for x in base.index],
        s=[[round(float(v), 2) for v in x.values] for x in (base, filt, tw, pool)],
        h=[int(v > 0) for v in h.shift(1).fillna(1).values],
        n=["換股規則（不看燈號）", "換股規則 ＋ 趨勢燈號（現行）", "加權指數（買進持有）", "股池等權（買進持有）"],
        c=["#8a6d1f", "#1f6fa8", "#9a9384", "#6a9a5a"], w=[1.8, 2.4, 1.4, 1.4], dash=[0, 0, 1, 1])
    old = _daily_equity([p for p in old_periods if p["rows"]], adj, R["hold"]) if old_periods else None
    if old is not None:
        o_ = old[1].reindex(base.index).ffill().fillna(100.0)
        data["s"].append([round(float(v), 2) for v in o_.values])
        data["n"].append("舊版只月換 ＋ 趨勢燈號（對照）")
        data["c"].append("#b85c38"); data["w"].append(1.4); data["dash"].append(1)
    uid = "eq" + base.index[-1].strftime("%y%m%d")
    heat = monthly_heat_html(filt, h, uid)
    js = _EQ_JS.replace("__JSON__", json.dumps(data, separators=(",", ":"))).replace("__ID__", uid)
    bt = 'style="border:1px solid #d9cfb8;background:#fffdf8;border-radius:16px;padding:3px 12px;font-size:12.5px;cursor:pointer;color:#6b5a30;margin-right:6px"'
    leg = "".join(f'<button type="button" data-k="{k}" style="border:1px solid #d9cfb8;background:#fffdf8;border-radius:16px;padding:3px 12px;font-size:12.5px;cursor:pointer;color:#4a463c;margin:0 6px 4px 0"><span class="dot" style="background:{c}"></span>{n}</button>'
                  for k, (n, c) in enumerate(zip(data["n"], data["c"])))
    ctrl = "".join(f'<button type="button" data-d="{d}" {bt}>{t}</button>' for t, d in (("全部", 0), ("近 3 年", 756), ("近 2 年", 504), ("近 1 年", 252), ("近 6 個月", 126), ("近 3 個月", 63)))
    note = ('<div class="sub">淨值已扣估算手續費與證交稅；粉紅底色 = 燈號紅燈（空手）期間，以收盤判斷、隔日生效。藍線是目前實際採用的策略（月選股＋分數掉落換股＋燈號）；橘色虛線是舊版只做月選股＋燈號，供對照。'
            '期間多數為回測模擬，且期間短，只能看相對表現，年化數字僅供參考。</div>')
    return (f'<div id="{uid}"><div class="card" style="padding:12px 14px;position:relative"><div class="cd" style="margin-bottom:6px"><b>淨值走勢</b>　<span style="font-size:12.5px;color:#6b5a30">'
            f'<b>在圖上按住拖曳框選一段時間，就會放大只看那一段</b>（手機也可以橫向拖曳）；滑過圖上任一天會顯示當天各線數值。</span></div>'
            f'<div style="margin-bottom:6px">{ctrl}</div><div class="eqleg" style="margin-bottom:6px"><span class="sub">點一下顯示／隱藏：</span>{leg}</div>'
            f'<svg class="eqmain" viewBox="0 0 720 310" width="100%" style="display:block;cursor:crosshair;touch-action:pan-y;user-select:none"></svg>'
            f'<div class="sub" style="margin:4px 0 2px">下方為<b>回撤曲線</b>（自區間內高點回落的幅度，越往下越痛）；主圖上 <span style="color:#c0392b">▲</span> 是燈號版站回確認後進場、<span style="color:#2e7d32">▼</span> 是紅燈出場，滑鼠停在三角形上會顯示日期。</div>'
            f'<svg class="eqdd" viewBox="0 0 720 96" width="100%" style="display:block"></svg>'
            f'<div class="eqtip" style="display:none;position:absolute;top:70px;background:#fffdf8;border:1px solid #d9cfb8;border-radius:8px;padding:6px 10px;font-size:12px;line-height:1.5;pointer-events:none;box-shadow:0 2px 6px rgba(0,0,0,.12);z-index:3"></div>'
            f'</div><div class="eqinfo sub" style="margin:8px 0 4px"></div>'
            f'<div class="eqcards picks" style="grid-template-columns:repeat(auto-fit,minmax(210px,1fr));margin:8px 0"></div>{note}{heat}<script>{js}</script></div>')


# ───────────────────────── 4. 策略自動模擬倉位（燈號進出場） ─────────────────────────
AUTO_START, AUTO_END = "<!--AUTO-->", "<!--/AUTO-->"
HIST_START, HIST_END = "<!--HIST-->", "<!--/HIST-->"


def auto_sim(sigs, raw, adj, hold, names):
    """從頭重播一次「照策略＋燈號」的模擬交易（每次執行都重算，所以結果固定、不會因重跑而重複）。
    規則：每個訊號日之後的『下一個交易日』起，採用該月前 3 名；燈號 > 0 才持有；
         月選股／分數掉落換股、燈號轉紅出場、燈號回場（站回 120 日線後確認 2 天），都以『該日收盤價』成交（Actions 在收盤後執行，所以等於執行當下的價格）。"""
    idx = raw.index
    sigs = sorted(sigs, key=lambda x: x[0])
    if not sigs:
        return [], {}
    sd = pd.DatetimeIndex([s[0] for s in sigs])
    h = (hold.reindex(idx).ffill().fillna(1.0) > 0)
    start = idx.searchsorted(sd[0], side="right")
    openp, trades, cur_k, flat_since = {}, [], -1, None

    def close(sid, t, reason):
        o = openp.pop(sid)
        px = raw[sid].iloc[t]
        ret = adj[sid].iloc[t] / adj[sid].iloc[o["i"]] - 1 if sid in adj.columns else px / o["px"] - 1
        o.update(exit_date=idx[t], exit_px=float(px), ret=float(ret), net=float((1 + ret) * (1 - SELL) / (1 + BUY) - 1), reason_out=reason, open=False)
        trades.append(o)

    for t in range(start, len(idx)):
        k = int(sd.searchsorted(idx[t], side="left")) - 1
        if k < 0:
            continue
        new_sig = k != cur_k
        cur_k = k
        picks = [sid for sid, _ in sigs[k][2] if sid in raw.columns and pd.notna(raw[sid].iloc[t])]
        want = set(picks) if h.iloc[t] else set()
        for sid in list(openp):
            if sid not in want:
                close(sid, t, "紅燈出場" if not h.iloc[t] else (f"換股：{sw.reason(sigs[k][0], sid)}" if sw.reason(sigs[k][0], sid) else "月選股換股"))
        for sid in picks:
            if sid in want and sid not in openp:
                openp[sid] = dict(sid=sid, name=names.get(sid, ""), sig=sigs[k][0], src=sigs[k][1], k=k, entry_date=idx[t], entry_px=float(raw[sid].iloc[t]),
                                  i=t, reason_in=(("換股買進" if sigs[k][0] in sw.SWAPS else "月選股進場") if new_sig else "確認後回場"), open=True)
        if not openp and flat_since is None:
            flat_since = idx[t]
        elif openp:
            flat_since = None
    last = len(idx) - 1
    for sid, o in list(openp.items()):
        px = raw[sid].iloc[last]
        ret = adj[sid].iloc[last] / adj[sid].iloc[o["i"]] - 1 if sid in adj.columns else px / o["px"] - 1
        o2 = dict(o, exit_date=idx[last], exit_px=float(px), ret=float(ret), net=float((1 + ret) * (1 - SELL) / (1 + BUY) - 1), reason_out="持有中", open=True)
        trades.append(o2)
    now = dict(last=idx[last], flat_since=flat_since, light_on=bool(h.iloc[-1]), picks=[sid for sid, _ in sigs[-1][2]], sig=sigs[-1][0], n_open=len(openp))
    return trades, now


def write_open(out: Path, X):
    """記下目前模擬持有與最新名單的代號，給股池維護程式用（持有中的股票不會被建議剔除）。"""
    keep = {t["sid"] for t in X.get("trades", []) if t["open"]}
    if X.get("now"):
        keep |= set(X["now"].get("picks", []))
    (out / "sim_open.txt").write_text("\n".join(sorted(keep)), encoding="utf-8")


def auto_events(trades, last_date):
    ev = []
    for t in trades:
        if t["entry_date"] == last_date:
            ev.append(("買進", t))
        if not t["open"] and t["exit_date"] == last_date:
            ev.append(("賣出", t))
    return ev


def auto_now_html(trades, now, R, hold_days=None):
    if not now:
        return ""
    op = sorted([t for t in trades if t["open"]], key=lambda x: x["sid"])
    ev = auto_events(trades, now["last"])
    evh = "".join(f'<li><b class="{"buy" if k == "買進" else "sell"}">{k}</b> {t["sid"]} {html.escape(str(t["name"]))} @ {t["entry_px"] if k == "買進" else t["exit_px"]:,.2f}（{t["reason_in"] if k == "買進" else t["reason_out"]}）</li>' for k, t in ev)
    evh = (f'<div class="chg {"red" if R["state"] == 0 else "green"}"><b>{now["last"].date()} 模擬進出場</b>：請在<b>下一個交易日開盤</b>依此下單（若你要跟單）<ul style="margin:6px 0 0 18px">{evh}</ul></div>') if ev else ""
    if op:
        rows = "".join(f'<tr><td class="l"><b>{t["sid"]}</b> {html.escape(str(t["name"]))}{fx.badge(t["sid"])} {fx.klink(t["sid"])}</td><td>{t["entry_date"].strftime("%m/%d")}</td><td>{t["entry_px"]:,.2f}</td><td>{t["exit_px"]:,.2f}</td>'
                       f'<td class="{_cls(t["net"])}"><b>{_p(t["net"])}</b></td><td class="l">{t["reason_in"]}</td></tr>' for t in op)
        body = (f'<div class="tw"><table><tr><th class="l">模擬持有中</th><th>進場日</th><th>進場價</th><th>最新價</th><th>損益<br><small>扣估算成本</small></th><th class="l">進場原因</th></tr>{rows}</table></div>')
        st = f'目前持有 {len(op)} 檔（依 {now["sig"].date()} 訊號名單）。'
    else:
        why = (("燈號為紅燈（兩條趨勢線都跌破 120 日線），依規則空手。" if R["state"] == 0 else f"燈號已站回 120 日線，但還在進場確認期（第 {R.get('pending', 0)}/{R.get('confirm', 2)} 天），確認完才回場。")
               if not now["light_on"] else "目前沒有符合進場條件的名單，等待下一次月選股或換股。")
        since = f"自 {now['flat_since'].date()} 起空手。" if now.get("flat_since") is not None else ""
        body = f'<div class="box"><b>目前模擬倉位：空手。</b>{why}{since}</div>'
        st = ""
    nxt = ('<div class="sub" style="margin-top:6px">運作方式：每次 Actions 執行（平日收盤後）都會檢查燈號；月選股或換股訊號出現後，<b>下一個交易日收盤價</b>模擬成交，燈號轉紅時以<b>當日收盤價</b>模擬出場，'
           '燈號轉回黃／綠後，要<b>連續 2 個交易日</b>站穩，第 2 天收盤價才回場（避免來回洗盤）。這是<b>模擬</b>，不會真的下單；成交價為收盤價，實際下單請在隔天開盤，價格會有落差。</div>')
    return f'{AUTO_START}<h2>策略模擬持倉（依燈號自動進出）</h2>{evh}{body}<div class="sub" style="margin-top:6px">{st}</div>{nxt}{AUTO_END}'


def auto_detail_html(sigs, trades, names):
    """依訊號月份分組：每月名單、燈號版實際進出場、空手月份。"""
    if not sigs:
        return ""
    by = {}
    for t in trades:
        by.setdefault(t["k"], []).append(t)
    sg = sorted(sigs, key=lambda x: x[0])
    closed = [t for t in trades if not t["open"]]
    wins = np.mean([t["net"] > 0 for t in closed]) if closed else np.nan
    avg = np.mean([t["net"] for t in closed]) if closed else np.nan
    days = np.mean([(t["exit_date"] - t["entry_date"]).days for t in closed]) if closed else np.nan
    head = (f'<div class="picks stat3" style="grid-template-columns:repeat(3,1fr);margin-bottom:12px">'
            f'<div class="card"><div class="cd">燈號版已結束交易</div><div class="sc" style="font-size:26px">{len(closed)} 筆</div><div class="cd">勝率 {"–" if pd.isna(wins) else f"{wins:.0%}"}</div></div>'
            f'<div class="card"><div class="cd">平均每筆（扣估算成本）</div><div class="sc {_cls(avg)}" style="font-size:26px">{_p(avg)}</div><div class="cd">平均持有 {"–" if pd.isna(days) else f"{days:.0f}"} 天</div></div>'
            f'<div class="card"><div class="cd">資料來源</div><div class="sc" style="font-size:26px">{sum(1 for t in closed if t["src"] == "實際記錄")} / {sum(1 for t in closed if t["src"] != "實際記錄")}</div><div class="cd">實際記錄 / 回測模擬 交易筆數</div></div></div>')
    blocks = []
    INF = pd.Timestamp("2100-01-01")
    for k in range(len(sg) - 1, -1, -1):
        d, src, picks = sg[k]
        wend = sg[k + 1][0] if k + 1 < len(sg) else INF   # 本月視窗：(訊號日, 下次訊號日]
        tag = '<span class="tag s-a">實際記錄</span>' if src == "實際記錄" else '<span class="tag s-b">回測模擬・燈號版</span>'
        nm = "、".join(f'{s} {names.get(s, "")}' for s, _ in picks)
        s_ = sw.SWAPS.get(d)
        tag = ('<span class="tag s-o">換股</span>' if s_ else '<span class="tag s-o">月選股</span>') + tag
        why_ = f'<div class="sub" style="margin-bottom:4px">{html.escape(sw.swap_line(d, s_, names).split("：", 1)[1])}{"（事後補記）" if s_["late"] else ""}</div>' if s_ else ""
        tr = sorted([t for t in trades if t["entry_date"] <= wend and t["exit_date"] > d], key=lambda x: (x["entry_date"] > d, x["entry_date"], x["sid"]))
        if tr:
            rows, ex_net = "", []
            for t in tr:
                carried = t["entry_date"] <= d
                ent = (f'<span style="color:#8a8473">續抱</span><br><small>{t["entry_date"].strftime("%m/%d")} @ {t["entry_px"]:,.2f}</small>' if carried
                       else f'{t["entry_date"].strftime("%m/%d")} @ {t["entry_px"]:,.2f}<br><small>{t["reason_in"]}</small>')
                if t["open"]:
                    out_ = f'<span style="color:#1f5fa8">持有中</span><br><small>{t["exit_date"].strftime("%m/%d")} @ {t["exit_px"]:,.2f}</small>'
                    res = f'<td class="{_cls(t["net"])}"><b>{_p(t["net"])}</b><br><small>至今</small></td>'
                    ex_net.append(t["net"])
                elif t["exit_date"] <= wend:
                    out_ = f'{t["exit_date"].strftime("%m/%d")} @ {t["exit_px"]:,.2f}<br><small>{t["reason_out"]}</small>'
                    res = f'<td class="{_cls(t["net"])}"><b>{_p(t["net"])}</b><br><small>整筆</small></td>'
                    ex_net.append(t["net"])
                else:
                    out_, res = '<span style="color:#8a8473">續抱至下一期</span>', '<td>–</td>'
                rows += f'<tr><td class="l">{t["sid"]} {html.escape(str(t["name"]))}</td><td>{ent}</td><td>{out_}</td>{res}</tr>'
            body = f'<div class="tw"><table><tr><th class="l">股票</th><th>進場</th><th>出場</th><th>損益<br><small>整筆・扣成本</small></th></tr>{rows}</table></div>'
            sumry = f'<span class="pr {_cls(np.mean(ex_net))}">本期結束 {len(ex_net)} 筆平均 {_p(np.mean(ex_net))}</span>' if ex_net else ""
        else:
            body = '<div class="sub" style="padding:4px 2px">本期空手：燈號紅燈，沒有持股。</div>'
            sumry = ""
        blocks.append(f'<div class="period"><div class="ph"><span><b>{d.strftime("%Y-%m-%d")}</b> 訊號 · {tag}</span><span>{sumry}</span></div>{why_}<div class="sub" style="margin-bottom:6px">本期名單：{html.escape(nm)}</div>{body}</div>')
    keep = 3
    top = "".join(blocks[:keep])
    rest = (f'<details class="fold"><summary>展開更早的 {len(blocks)-keep} 期</summary>' + "".join(blocks[keep:]) + "</details>") if len(blocks) > keep else ""
    note = ('<div class="sub" style="margin-top:8px">燈號版 = 照規則 B 名單（月選股＋分數掉落換股），且只在燈號為黃／綠燈時持有：紅燈那天收盤出場；轉回黃／綠燈後連續 2 個交易日站穩，第 2 天收盤回場。報酬以還原權息價計、已扣估算手續費與證交稅。'
            '「回測模擬」不是你實際買的；不看燈號、每次都進場的版本在下方摺疊區。</div>')
    return head + top + rest + note


def block_patch(index_f: Path, start: str, end: str, block: str):
    if not index_f.exists():
        return False
    t = index_f.read_text(encoding="utf-8")
    i, j = t.find(start), t.find(end)
    if i < 0 or j < 0:
        return False
    index_f.write_text(t[:i] + block + t[j + len(end):], encoding="utf-8")
    return True


# ───────────────────────── 5. 今日一句話 / 過往月報目錄 / 實盤追蹤 ─────────────────────────
HERO_START, HERO_END = "<!--HERO-->", "<!--/HERO-->"
MON_START, MON_END = "<!--MON-->", "<!--/MON-->"
ARCH_START, ARCH_END = "<!--ARCH-->", "<!--/ARCH-->"
HEALTH_START, HEALTH_END = "<!--HEALTH-->", "<!--/HEALTH-->"
BT_MDD = -0.47  # 回測加燈號後的最大回落（476 檔名單）


def today_taipei():
    return pd.Timestamp.now(tz="Asia/Taipei").tz_localize(None).normalize()


def stale_days(last):
    return int((today_taipei() - pd.Timestamp(last).normalize()).days)


def next_month_run(last):
    d = pd.Timestamp(last)
    t = pd.Timestamp(d.year, d.month, 11)
    return t if d.day < 11 else (t + pd.offsets.MonthBegin(1)).replace(day=11)


def hero_html(R, now, trades, mon):
    cls = {2: "green", 1: "yellow", 0: "red"}[R["state"]]
    ev = auto_events(trades, now["last"]) if now else []
    op = [t for t in trades if t["open"]]
    if ev:
        acts = "；".join(f'{k} {t["sid"]} {t["name"]} @ {t["entry_px"] if k == "買進" else t["exit_px"]:,.2f}（{t["reason_in"] if k == "買進" else t["reason_out"]}）' for k, t in ev)
        big, sub = "今日有動作", f"{acts}。若要跟單，請於<b>下一個交易日開盤</b>下單。"
    elif op:
        big = f"持有 {len(op)} 檔，今日無動作"
        sub = "、".join(f'{t["sid"]} {t["name"]}（{t["net"]*100:+.1f}%）' for t in op) + f"。下次月選股約 {next_month_run(now['last']).strftime('%m/%d')}（中途觸發換股會另外通知）。"
    elif R["state"] == 0:
        big, sub = "空手觀望", f"燈號紅燈：股池與大盤都在 120 日線下。等任一條站回 120 日線並連續 2 天站穩才進場；下次月選股約 {next_month_run(now['last']).strftime('%m/%d')}。"
    elif R.get("pending", 0) and R["state"] > 0:
        big, sub = "空手，進場確認中", f"燈號已站回 120 日線，確認第 {R['pending']}/{R.get('confirm', 2)} 天；確認完成當天收盤才模擬進場。下次月選股約 {next_month_run(now['last']).strftime('%m/%d')}。"
    else:
        big, sub = "空手，等待名單", f"燈號為{ {2:'綠燈',1:'黃燈'}[R['state']] }，可進場；下次月選股約 {next_month_run(now['last']).strftime('%m/%d')} ；依目前名單模擬進場。"
    s_ = sw.SWAPS.get(now["last"]) if now else None
    if s_:
        out_ = "、".join(s_["out"]); in_ = "、".join(s_["in_"])
        sub += f"<br>🔁 <b>今天觸發換股</b>：{out_} → {in_}（下一個交易日執行；空手期間只更新名單）。"
    warn = ""
    sd = stale_days(R["date"])
    if sd > 4:
        warn += f'<span class="hb bad">⚠ 資料更新至 {R["date"].date()}，已 {sd} 天未更新，請檢查 Actions</span>'
    if mon and mon.get("level", 0) >= 1:
        warn += f'<span class="hb {"bad" if mon["level"] >= 2 else "mid"}">實盤追蹤：{mon["label"]}</span>'
    lamp = {"green": "🟢 綠燈", "yellow": "🟡 黃燈", "red": "🔴 紅燈"}[cls]
    # 今天要做什麼：有動作就列出『賣／買』與複製按鈕，沒動作就明說不用下單
    if ev:
        parts, lines = [], []
        for k, t in sorted(ev, key=lambda x: 0 if x[0] == "賣出" else 1):
            parts.append(f'<b class="{"buy" if k == "買進" else "sell"}">{k}</b> {t["sid"]} {html.escape(str(t["name"]))}{fx.badge(t["sid"])} {fx.klink(t["sid"])}')
            lines.append(f'{k} {t["sid"]} {t["name"]}')
        todo = f'👉 <b>今天要做：</b>下一個交易日開盤 {"、".join(parts)}。' + fx.copy_btn(lines) + fx.flag_note([t["sid"] for k, t in ev if k == "買進"])
    elif op:
        todo = "👉 <b>今天要做：不用下單</b>，續抱即可。" + fx.flag_note([t["sid"] for t in op])
    elif R["state"] == 0:
        todo = "👉 <b>今天要做：不用下單</b>，維持空手。"
    else:
        todo = "👉 <b>今天要做：不用下單</b>，等待下次月選股／確認期結束。"
    return (f'{HERO_START}<div class="hero {cls}"><div class="hk">今日一句話 · 資料至 {R["date"].date()} 收盤</div>'
            f'<div class="ht">{big}</div><div class="hs">{sub}</div><div class="hs" style="margin-top:8px;font-size:15px">{todo}</div><div class="hr"><span class="hb">{lamp}</span>{warn}</div></div>{HERO_END}')


def archive_html(out: Path):
    hdir = out / "history"
    files = sorted(hdir.glob("20??-??.html"), reverse=True) if hdir.exists() else []
    ph = out / "picks_history.csv"
    tops = {}
    if ph.exists():
        h = pd.read_csv(ph, dtype={"stock_id": str})
        for d, g in h.groupby("date"):
            tops[str(d)[:7]] = "、".join(f"{r.stock_id} {r.name}" for r in g.sort_values("rank").itertuples())
    if not files:
        body = '<div class="sub">尚無已存檔的月報。每月 11 日出爐後會自動加入這裡。</div>'
    else:
        body = "".join(f'<li><a href="history/{f.name}"><b>{f.stem}</b></a>　<span class="sub">{html.escape(tops.get(f.stem, ""))}</span></li>' for f in files)
        body = f'<ul class="arch">{body}</ul>'
    pf = sorted(out.glob("pool_review_20??-??.html"), reverse=True)
    if pf:
        pbody = "".join(f'<li><a href="{f.name}"><b>{f.stem[12:]}</b></a>　<span class="sub">股池半年檢查：建議新增／剔除／觀察中</span></li>' for f in pf)
    else:
        pbody = '<div class="sub">尚無股池檢查報告。每年 1、7 月 11 日後會自動產生，也可在 Actions 手動執行。</div>'
    pbody = f'<ul class="arch">{pbody}</ul><div class="sub">只是提案，不會自動改名單；同意才把 stocks_proposed.xlsx 改名 stocks.xlsx 覆蓋。</div>'
    tab = ("var a=this.parentNode.parentNode;a.querySelectorAll('.tp').forEach(function(x){x.style.display='none'});"
           "a.querySelectorAll('.tb').forEach(function(x){x.style.fontWeight='400';x.style.borderBottom='2px solid transparent'});"
           "a.querySelector('#'+this.dataset.t).style.display='block';this.style.fontWeight='700';this.style.borderBottom='2px solid #c0392b'")
    btn = 'style="background:none;border:0;border-bottom:2px solid transparent;padding:6px 12px;font-size:15px;cursor:pointer;color:inherit"'
    return (f'{ARCH_START}<div class="box"><div class="tabs">'
            f'<button class="tb" data-t="tp-m" {btn.replace("transparent", "#c0392b").replace("font-size", "font-weight:700;font-size")} onclick="{tab}">月報</button>'
            f'<button class="tb" data-t="tp-p" {btn} onclick="{tab}">股池檢查（{len(pf)}）</button></div>'
            f'<div class="tp" id="tp-m">{body}</div><div class="tp" id="tp-p" style="display:none">{pbody}</div></div>{ARCH_END}')


def port_returns(trades, adj):
    """模擬倉位的逐日報酬（每檔 1/3 資金、空檔放現金），含估算成本。"""
    idx = adj.index
    r = pd.Series(0.0, index=idx)
    for t in trades:
        if t["sid"] not in adj.columns:
            continue
        a, b = idx.get_loc(t["entry_date"]), idx.get_loc(t["exit_date"])
        if b > a:
            r.iloc[a + 1:b + 1] += (adj[t["sid"]].iloc[a + 1:b + 1] / adj[t["sid"]].iloc[a:b].values - 1).values / 3
        r.iloc[a] -= BUY / 3
        if not t["open"]:
            r.iloc[b] -= SELL / 3
    return r


def monitor_calc(trades, adj, R, since):
    if since is None:
        return dict(level=0, label="尚無實盤紀錄", since=None)
    r = port_returns(trades, adj)
    r = r[r.index > pd.Timestamp(since)]
    if len(r) < 5:
        return dict(level=0, label="累積中", since=since, n=len(r))
    eq = (1 + r).cumprod()
    pool = R["pool"].reindex(r.index).ffill()
    pool = pool / pool.iloc[0]
    n = len(r)
    win = min(126, n)
    sp = (eq.iloc[-1] / eq.iloc[-win] if win < n else eq.iloc[-1]) - 1
    pp = (pool.iloc[-1] / pool.iloc[-win] if win < n else pool.iloc[-1]) - 1
    gap = sp - pp
    mdd = float((eq / eq.cummax() - 1).min())
    closed = [t for t in trades if not t["open"] and t["src"] == "實際記錄"][-12:]
    wr = np.mean([t["net"] > 0 for t in closed]) if len(closed) >= 8 else None
    m = r.resample("ME").apply(lambda x: (1 + x).prod() - 1)
    streak = 0
    for v in m.values[::-1]:
        if v < 0:
            streak += 1
        else:
            break
    if len(m) < 3:
        streak = 0
    checks = []

    def lvl(v, a, b, lowbad=True):
        return 2 if (v < b if lowbad else v > b) else (1 if (v < a if lowbad else v > a) else 0)

    if n >= 100:
        checks.append(("近 6 個月相對股池", f"{gap*100:+.1f} 個百分點", "落後 15 點注意、30 點警示", lvl(gap, -0.15, -0.30)))
    checks.append(("自高點最大回落", f"{mdd*100:.1f}%", "−37% 注意、−47%（回測極值）警示", lvl(mdd, -0.37, -0.47)))
    if wr is not None:
        checks.append(("近 12 筆勝率", f"{wr:.0%}", "<40% 注意、<30% 警示（回測約 59%）", lvl(wr, 0.40, 0.30)))
    if len(m) >= 3:
        checks.append(("連續虧損月數", f"{streak} 個月", "3 個月注意、5 個月警示", lvl(streak, 2, 4, lowbad=False)))
    level = max([c[3] for c in checks], default=0)
    label = ["正常", "注意：實盤表現開始偏離回測", "警示：實盤明顯偏離回測，請重新檢視策略與部位"][level]
    return dict(level=level, label=label, since=since, n=n, eq=eq, pool=pool, cum=float(eq.iloc[-1] - 1), pcum=float(pool.iloc[-1] - 1), mdd=mdd, checks=checks)


def monitor_html(mon):
    if mon.get("since") is None:
        body = ('<div class="box">尚無實盤紀錄。第一次出月報（每月 11 日後）之後，這裡會開始追蹤<b>從那天起</b>的模擬倉位績效，並與回測預期比對：'
                '是否落後股池、回撤是否逼近回測極值（−47%）、近 12 筆勝率、連續虧損月數。回測期間的模擬紀錄不計入，因為那是選策略時已看過的資料。</div>')
        return f"{MON_START}<h2>實盤追蹤（是否偏離回測）</h2>{body}{MON_END}"
    if "eq" not in mon:
        return f'{MON_START}<h2>實盤追蹤（是否偏離回測）</h2><div class="box">自 {pd.Timestamp(mon["since"]).date()} 起累積中（資料還不到 5 個交易日）。</div>{MON_END}'
    col = {0: "green", 1: "yellow", 2: "red"}[mon["level"]]
    rows = "".join(f'<tr><td class="l">{n}</td><td><b>{v}</b></td><td class="l"><small>{rule}</small></td><td>{["✅ 正常", "⚠ 注意", "🚨 警示"][l]}</td></tr>' for n, v, rule, l in mon["checks"])
    w, h = 340, 120
    eq, pool = mon["eq"], mon["pool"]
    lo, hi = min(eq.min(), pool.min()) * 0.98, max(eq.max(), pool.max()) * 1.02
    X = lambda i: 4 + i / max(len(eq) - 1, 1) * (w - 8)
    Y = lambda v: h - 14 - (v - lo) / ((hi - lo) or 1) * (h - 24)
    pl = lambda s, c, d="": f'<polyline fill="none" stroke="{c}" stroke-width="2" {d} points="' + " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(s.values)) + '"/>'
    svg = (f'<svg viewBox="0 0 {w} {h}" width="100%" style="display:block;margin-top:6px;max-width:520px">{pl(pool, "#9a9384", DASH)}{pl(eq, "#1f6fa8")}'
           f'<text x="4" y="{h-2}" font-size="10" fill="#a89f88">{eq.index[0].strftime("%Y/%m/%d")}</text><text x="{w-4}" y="{h-2}" font-size="10" fill="#a89f88" text-anchor="end">{eq.index[-1].strftime("%Y/%m/%d")}</text></svg>')
    return (f'{MON_START}<h2>實盤追蹤（是否偏離回測）</h2><div class="chg {col}"><b>{mon["label"]}</b>　自 {pd.Timestamp(mon["since"]).date()} 起 {mon["n"]} 個交易日：策略 <b class="{_cls(mon["cum"])}">{mon["cum"]*100:+.1f}%</b>，同期股池 {mon["pcum"]*100:+.1f}%。</div>'
            f'<div class="tw"><table><tr><th class="l">檢查項目</th><th>目前</th><th class="l">門檻</th><th>狀態</th></tr>{rows}</table></div>'
            f'<div class="card" style="margin-top:10px;padding:10px 14px"><div class="cd"><span class="dot" style="background:#1f6fa8"></span>策略模擬淨值　<span class="dot" style="background:#9a9384"></span>股池等權（同期）</div>{svg}</div>'
            f'<div class="sub" style="margin-top:6px">回測參考（2019–2026，換股規則＋燈號）：年化約 124%、最大回落約 −37%（規則與名單皆事後挑選，合理預期約 15~30%；警示門檻沿用較長期回測的 −47%）。這是模擬倉位（收盤價成交、已扣估算成本），不是你的真實帳戶；時間越短，數字越不可靠。</div>{MON_END}')


def health_html(cache: Path, today=None):
    """資料健康度：股價／月營收／財報／大盤是否新鮮，過期檔數與名單。"""
    today = pd.Timestamp(today) if today is not None else pd.Timestamp.now(tz="Asia/Taipei").tz_localize(None).normalize()
    try:
        u = pd.read_csv(cache / "universe.csv.gz", dtype={"stock_id": str})
        nm = u.set_index("stock_id")["name"].to_dict()
        px = pd.read_csv(cache / "prices.csv.gz", usecols=["date", "stock_id", "close"], dtype={"stock_id": str}, parse_dates=["date"]).dropna(subset=["close"])
        last_by = px.groupby("stock_id")["date"].max()
        dmax = last_by.max()
        ids = list(u["stock_id"])
        lag_days = (today - dmax).days
        stale = [s for s in ids if s not in last_by.index or (dmax - last_by[s]).days > 5]
        stale_pct = len(stale) / max(len(ids), 1)
        try:
            bm = pd.read_csv(cache / "benchmark.csv.gz", parse_dates=["date"])
            bm_last = bm["date"].max()
        except Exception:
            bm_last = None
        rv = pd.read_csv(cache / "month_revenue.csv.gz", dtype={"stock_id": str})
        exp = (today.replace(day=1) - pd.DateOffset(months=1 if today.day >= 11 else 2))
        ry, rm = exp.year, exp.month
        have_rev = set(rv[(rv.revenue_year == ry) & (rv.revenue_month == rm)]["stock_id"])
        rev_pct = len(have_rev & set(ids)) / max(len(ids), 1)
        inc = pd.read_csv(cache / "income.csv.gz", usecols=["date", "stock_id"], dtype={"stock_id": str})
        qlast = inc.groupby("stock_id")["date"].max()
        qmode = qlast.mode().iloc[0]
        fin_pct = float((qlast.reindex(ids) >= qmode).mean())
    except Exception as ex_:
        return f'{HEALTH_START}<div class="box">資料健康度暫時無法計算（{type(ex_).__name__}）。</div>{HEALTH_END}'
    def tone(ok, warn):
        return ("ok", "正常") if ok else (("warn", "注意") if warn else ("bad", "異常"))
    items = []
    t = tone(lag_days <= 4, lag_days <= 7)
    items.append(("股價最新日", f"{dmax.date()}", f"距今 {lag_days} 天（週末／連假屬正常）", t))
    t = tone(stale_pct <= 0.03, stale_pct <= 0.10)
    items.append(("股價過期檔數", f"{len(stale)} / {len(ids)}", f"落後最新日超過 5 天的檔數（{stale_pct:.0%}）", t))
    if bm_last is not None:
        gap = (dmax - bm_last).days
        items.append(("大盤指數最新日", f"{bm_last.date()}", "與股價最新日一致" if gap == 0 else f"與股價相差 {gap} 天", tone(abs(gap) <= 1, abs(gap) <= 4)))
    t = tone(rev_pct >= 0.9 or (today.day < 15 and rev_pct >= 0.5), rev_pct >= 0.7)
    items.append((f"{ry}/{rm:02d} 月營收", f"{rev_pct:.0%}", f"已有該月營收的比例（每月 10 日前後陸續公布）", t))
    t = tone(fin_pct >= 0.9, fin_pct >= 0.75)
    items.append(("最新一季財報", f"{fin_pct:.0%}", f"已更新到 {qmode} 的比例", t))
    col = {"ok": "#2e7d32", "warn": "#b7791f", "bad": "#c0392b"}
    worst = "bad" if any(i[3][0] == "bad" for i in items) else ("warn" if any(i[3][0] == "warn" for i in items) else "ok")
    head = {"ok": "資料狀態正常", "warn": "有幾項需要留意", "bad": "有資料異常，請先看下面標紅的項目"}[worst]
    cards = "".join(
        f'<div class="card"><div class="cd">{a}</div><div class="sc" style="font-size:22px">{b}</div><div class="cd"><b style="color:{col[t[0]]}">● {t[1]}</b>　{c}</div></div>'
        for a, b, c, t in items)
    sl = ""
    if stale:
        sl = ('<details class="fold"><summary>過期的股票（' + str(len(stale)) + ' 檔）</summary><div class="sub" style="padding:6px 0">'
              + "、".join(f"{s} {nm.get(s,'')}" for s in stale[:60]) + ("…" if len(stale) > 60 else "")
              + "<br>可能是停牌、下市、改代號，或 Yahoo 暫時抓不到；連續兩次股池檢查都被標記才會建議剔除。</div></details>")
    return (f'{HEALTH_START}<div class="chg" style="border-left:5px solid {col[worst]};padding:8px 12px;margin-bottom:8px"><b style="color:{col[worst]}">{head}</b></div>'
            f'<div class="picks" style="grid-template-columns:repeat(auto-fit,minmax(210px,1fr))">{cards}</div>{sl}{HEALTH_END}')
