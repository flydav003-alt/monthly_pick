"""換股規則：每月選股之外，月中任一持股「動能分比進場掉 MOM_DROP」或「估值分掉 VAL_DROP」就換股。
換上的是當天排名最高、未持有、且本期沒被換掉過的股票；下一次月選股時重新計算。
門檻只寫在這個檔案。"""
from pathlib import Path

import numpy as np
import pandas as pd

import six_gates as sg

MOM_DROP, VAL_DROP = 40, 20
RULE_TEXT = f"動能分比進場掉 {MOM_DROP} 以上，或估值分掉 {VAL_DROP} 以上"
SWAPS = {}  # 訊號日 -> dict(out=[代號], in_=[代號], why={代號: 原因}, late=bool)

HIST_COLS = ["date", "rank", "stock_id", "name", "close", "score", "kind", "since", "mom0", "val0", "sold", "why", "late"]


def daily_factors(cache: Path, raw, adj, dates, weights):
    """指定日期的排名與因子分。回傳 {日期: (依分數排序的代號, {代號: dict(score, rev, cfo, val, mom)})}。"""
    idx = raw.index
    dates = sorted({d for d in map(pd.Timestamp, dates) if d in idx})
    if not dates:
        return {}
    rd = lambda n: pd.read_csv(sg.csvpath(cache, n), dtype={"stock_id": str})
    Q = sg.quarterly_features(rd("income"), rd("balance"), rd("cashflow"), [])
    M = sg.monthly_features(rd("month_revenue"))
    cal = pd.Series(idx, index=idx)
    mgrid = sorted(cal[cal.dt.day >= 11].groupby(lambda d: (d.year, d.month)).min().tolist())

    def panel(ds):
        g = raw.loc[ds].stack().rename("close").reset_index()
        g.columns = ["date", "stock_id", "close"]
        g = g.sort_values("date")
        P = pd.merge_asof(g, Q, left_on="date", right_on="avail", by="stock_id", direction="backward", tolerance=pd.Timedelta(days=400))
        P = pd.merge_asof(P.sort_values("date"), M, left_on="date", right_on="mavail", by="stock_id", direction="backward", tolerance=pd.Timedelta(days=100))
        P = P.sort_values(["stock_id", "date"]).reset_index(drop=True)
        e = P["eps_ttm"]
        P["pe"] = (P.close / e).where(e > 0)
        P["ey"] = e / P.close
        return P

    MP = panel(mgrid)  # 本益比自身分位用的月度樣本
    hist = {s: (g.date.values, g.pe.values) for s, g in MP.groupby("stock_id")}
    P = panel(dates)
    own = np.full(len(P), np.nan)
    for s, g in P.groupby("stock_id"):
        hd, hv = hist.get(s, (np.array([], dtype="datetime64[ns]"), np.array([])))
        pos = np.searchsorted(hd, g.date.values, side="left")
        for i, k, x in zip(g.index, pos, g.pe.values):
            prev = hv[max(0, k - 35):k]
            if len(prev) + 1 < 18 or np.isnan(x) or np.isfinite(prev).sum() + 1 < 12:
                continue
            own[i] = (prev[np.isfinite(prev)] < x).mean()
    P["pe_pct_own"] = own
    gr = P.rev_cagr3.where(P.rev_cagr3 > 0.03, P.yoy_12m)
    P["peg"] = (P.pe / (gr * 100)).where((gr > 0.03) & (P.pe > 0))
    loss = P.eps_ttm.notna() & (P.eps_ttm <= 0)
    P.loc[loss, "pe_pct_own"] = 1.0
    P.loc[loss, "peg"] = 1e6
    P["size_room"] = -np.log(P.rev_ttm.where(P.rev_ttm > 0))
    for gk, ms in sg.GATES.items():
        sc = pd.concat([sg.pct_score(P, m, s).rename(m) for m, s in ms], axis=1)
        P[gk] = sc.mean(axis=1).where(sc.notna().sum(axis=1) >= int(np.ceil(len(ms) / 2)))
        for m in sc.columns:
            P["s_" + m] = sc[m]
    P = P[P[list(sg.GATES)].notna().sum(axis=1) >= 5].copy()
    mom = (adj.shift(21) / adj.shift(126) - 1).loc[dates].stack().rename("mom").reset_index()
    mom.columns = ["date", "stock_id", "mom"]
    P = P.merge(mom, on=["date", "stock_id"], how="left")
    for f in weights:
        P["r_" + f] = P.groupby("date")[f].rank(pct=True) * 100
    P["score"] = sum(w * P["r_" + f].fillna(0) for f, w in weights.items()) / sum(weights.values())
    P = P.sort_values(["date", "score"], ascending=[True, False], kind="stable")
    cols = ["score", "r_s_yoy_3m", "r_g3", "r_g6", "r_mom"]
    out = {}
    for d, g in P.groupby("date", sort=True):
        ids = g.stock_id.tolist()
        out[pd.Timestamp(d)] = (ids, {s: dict(zip(("score", "rev", "cfo", "val", "mom"), v)) for s, v in zip(ids, g[cols].values)})
    return out


def check(now, mom0, val0):
    """回傳觸發原因；沒觸發回傳空字串。"""
    why = []
    if pd.notna(mom0) and pd.notna(now["mom"]) and now["mom"] <= mom0 - MOM_DROP:
        why.append(f"動能分 {mom0:.0f}→{now['mom']:.0f}")
    if pd.notna(val0) and pd.notna(now["val"]) and now["val"] <= val0 - VAL_DROP:
        why.append(f"估值分 {val0:.0f}→{now['val']:.0f}")
    return "、".join(why)


def step(p, F, cur, base, banned):
    """單日檢查。cur=目前代號(依名次)、base={代號: (mom0, val0)}。回傳 (新名單, 賣出{代號: 原因}, 買進[代號]) 或 None。"""
    if p not in F:
        return None
    ids, info = F[p]
    out = {}
    for s in cur:
        if s in info and s in base:
            why = check(info[s], *base[s])
            if why:
                out[s] = why
    if not out:
        return None
    skip = set(cur) | banned | set(out)
    pool = [x for x in ids if x not in skip]
    new, inn = [], []
    for s in cur:  # 新股遞補原本的名次位置
        if s in out:
            if pool:
                k = pool.pop(0)
                new.append(k)
                inn.append(k)
                base[k] = (info[k]["mom"], info[k]["val"])
        else:
            new.append(s)
    return new, out, inn


def sim_swaps(monthly, F, idx, end):
    """回測段：monthly=[(訊號日, 來源, [(代號, 分數)])]；在兩次月選股之間逐日檢查。回傳含換股期的訊號清單。"""
    res = []
    for i, (d, src, picks) in enumerate(monthly):
        res.append((d, src, picks))
        stop = monthly[i + 1][0] if i + 1 < len(monthly) else end
        cur = [s for s, _ in picks]
        base = {s: (F[d][1][s]["mom"], F[d][1][s]["val"]) for s in cur if d in F and s in F[d][1]}
        banned = set()
        for p in idx[(idx > d) & (idx < stop)]:
            r = step(p, F, cur, base, banned)
            if not r:
                continue
            cur, out, inn = r
            banned |= set(out)
            res.append((p, src, [(s, F[p][1].get(s, {}).get("score", 0.0)) for s in cur]))
            SWAPS[p] = dict(out=list(out), in_=inn, why=out, late=False)
    return res


# ───────── 實際紀錄（picks_history.csv） ─────────
def load_hist(f: Path):
    if not f.exists():
        return pd.DataFrame(columns=HIST_COLS)
    h = pd.read_csv(f, dtype={"stock_id": str, "sold": str, "why": str, "kind": str, "since": str})
    for c in HIST_COLS:
        if c not in h.columns:
            h[c] = np.nan
    h["kind"] = h["kind"].fillna("月選")
    h["since"] = h["since"].fillna(h["date"])
    for c in ("sold", "why"):
        h[c] = h[c].fillna("")
    h["late"] = h["late"].fillna(0).astype(int)
    return h[HIST_COLS]


def save_hist(h, f: Path):
    h.assign(score=pd.to_numeric(h["score"]).round(6)).to_csv(f, index=False, encoding="utf-8-sig")


def freeze(h):
    """每月只認第一次月選股；換股紀錄全部保留。"""
    m = h[h["kind"] == "月選"]
    first = m.groupby(m["date"].str[:7])["date"].transform("min")
    drop = m.index[m["date"] != first]
    if len(drop):
        print(f"移除月中重跑多寫的名單紀錄 {len(drop)} 列")
    return h.drop(drop).reset_index(drop=True)


def register(h):
    """把實際換股紀錄放進 SWAPS 供頁面顯示。"""
    for d, g in h[h["kind"] == "換股"].groupby("date"):
        sold = [x for x in str(g["sold"].iloc[0]).split(";") if x]
        why = dict(zip(sold, str(g["why"].iloc[0]).split(";")))
        SWAPS[pd.Timestamp(d)] = dict(out=sold, in_=list(g.loc[g["since"] == d, "stock_id"]), why=why, late=bool(g["late"].iloc[0]))


def act_sigs(h):
    return [(pd.Timestamp(d), "實際記錄", [(r.stock_id, float(r.score)) for r in g.sort_values("rank").itertuples()])
            for d, g in h.groupby("date")]


def catch_up(h, cache, raw, adj, weights, names, stop=None):
    """把最後一筆紀錄之後的交易日逐日檢查一次（含漏跑的日子）。stop 之前為止（不含）。回傳 (新紀錄, 本次新增換股)。"""
    if not len(h):
        return h, []
    idx = raw.index
    last_px = idx[-1]
    stop = pd.Timestamp(stop) if stop is not None else last_px + pd.Timedelta(days=1)
    last_rec = pd.Timestamp(h["date"].max())
    dates = [d for d in idx[(idx > last_rec) & (idx < stop)]]
    need = [pd.Timestamp(x) for x in h.loc[(h["date"] == h["date"].max()) & (h["mom0"].isna() | h["val0"].isna()), "since"]]
    if not dates and not need:
        return h, []
    F = daily_factors(cache, raw, adj, dates + need, weights)
    for i in h.index[(h["date"] == h["date"].max()) & (h["mom0"].isna() | h["val0"].isna())]:
        d, s = pd.Timestamp(h.at[i, "since"]), h.at[i, "stock_id"]
        if d in F and s in F[d][1]:
            h.at[i, "mom0"], h.at[i, "val0"] = round(F[d][1][s]["mom"], 2), round(F[d][1][s]["val"], 2)
    month_start = h.loc[h["kind"] == "月選", "date"].max()
    banned = set()
    for x in h.loc[(h["kind"] == "換股") & (h["date"] > month_start), "sold"]:
        banned |= set(x.split(";"))
    made = []
    for p in dates:
        g = h[h["date"] == h["date"].max()].sort_values("rank")
        cur = list(g["stock_id"])
        base = {r.stock_id: (r.mom0, r.val0) for r in g.itertuples()}
        r = step(p, F, cur, base, banned)
        if not r:
            continue
        new, out, inn = r
        banned |= set(out)
        ds = str(p.date())
        late = int(p < last_px)
        rows = []
        for n, s in enumerate(new, 1):
            old = g[g["stock_id"] == s]
            fresh = s in inn
            rows.append(dict(date=ds, rank=n, stock_id=s, name=names.get(s, ""), close=float(raw.at[p, s]), score=F[p][1].get(s, {}).get("score", np.nan),
                             kind="換股", since=ds if fresh else old["since"].iloc[0],
                             mom0=round(base[s][0], 2), val0=round(base[s][1], 2),
                             sold=";".join(out), why=";".join(out.values()), late=late))
        h = pd.concat([h, pd.DataFrame(rows)], ignore_index=True)
        made.append(dict(date=ds, late=bool(late), out=[(s, names.get(s, ""), w) for s, w in out.items()], in_=[(s, names.get(s, "")) for s in inn]))
    return h, made


def reason(d, sid):
    s = SWAPS.get(pd.Timestamp(d))
    return s["why"].get(sid, "") if s else ""


def official(h):
    """目前名單：(最後一次名單日, 本月月選日, 依名次的列, 本月已賣出{代號: 原因})。"""
    if not len(h):
        return None
    d = h["date"].max()
    g = h[h["date"] == d].sort_values("rank")
    md = h.loc[h["kind"] == "月選", "date"].max()
    sold = {}
    for r in h[(h["kind"] == "換股") & (h["date"] >= md)].itertuples():
        sold.update(zip(str(r.sold).split(";"), str(r.why).split(";")))
    return pd.Timestamp(d), pd.Timestamp(md), g, {k: v for k, v in sold.items() if k not in set(g["stock_id"])}


def swap_line(d, info, names):
    a = "、".join(f"{s} {names.get(s, '')}（{info['why'].get(s, '')}）" for s in info["out"])
    b = "、".join(f"{s} {names.get(s, '')}" for s in info["in_"])
    return f"{pd.Timestamp(d).date()} 訊號：賣出 {a} → 買進 {b}"
