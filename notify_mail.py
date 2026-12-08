"""寄出通知信（HTML + 純文字備援）。
用法：
  python notify_mail.py            讀 docs/alert.json（燈號變化 / 新月報 / 模擬進出場 / 實盤偏離）
  FAIL_RUN_URL=... python notify_mail.py --fail   Actions 執行失敗時的通知
Secrets：MAIL_USER、MAIL_APP_PASSWORD；MAIL_TO 可省略（預設寄給自己）。Gmail 需用「應用程式密碼」。"""
import html
import json
import os
import smtplib
import sys
from email.message import EmailMessage
from pathlib import Path

user, pw = os.environ.get("MAIL_USER", ""), os.environ.get("MAIL_APP_PASSWORD", "")
if not user or not pw:
    print("未設定 MAIL_USER / MAIL_APP_PASSWORD，略過寄信")
    sys.exit(1 if "--test" in sys.argv else 0)
repo = os.environ.get("GITHUB_REPOSITORY", "")
site = ""
if "/" in repo:
    o, r = repo.split("/", 1)
    site = f"https://{o}.github.io/{r}/"
COL = {2: ("#2e7d32", "#eaf5e8", "綠燈"), 1: ("#b7860b", "#fdf3d6", "黃燈"), 0: ("#c0392b", "#fdecea", "紅燈")}


def card(title, body, color="#c9a96b"):
    return f'<div style="background:#fffdf8;border:1px solid #e8dfcb;border-left:6px solid {color};border-radius:10px;padding:12px 16px;margin:12px 0"><div style="font-weight:700;margin-bottom:4px">{title}</div>{body}</div>'


def build_fail():
    url = os.environ.get("FAIL_RUN_URL", "")
    subj = "[選股月報] 執行失敗，請檢查"
    plain = f"GitHub Actions 執行失敗，請查看紀錄：{url}\n常見原因：Yahoo/FinMind 連線失敗、FinMind 額度用完、資料來源改版。燈號與模擬倉位這次沒有更新。"
    body = card("執行失敗", f'<div>燈號與模擬倉位<b>這次沒有更新</b>，首頁顯示的是上一次的資料。</div><div style="margin-top:6px"><a href="{html.escape(url)}">查看執行紀錄</a></div>'
                '<div style="color:#7a7467;font-size:13px;margin-top:6px">常見原因：Yahoo / FinMind 連線失敗、FinMind 額度用完、資料來源改版。通常隔天自動重跑就會恢復；連續失敗請檢查。</div>', "#c0392b")
    return subj, plain, body


def build_alert():
    d = json.loads(Path(os.environ.get("DOCS", "docs"), "alert.json").read_text(encoding="utf-8"))
    fg, bg, nm = COL[d["state"]]
    subj = f"[選股月報] {d['title'] or '通知'}"
    parts, pl = [], [f"{d['date']} 燈號：{d['state_name']}（股池 {d['pool_gap']*100:+.1f}%、大盤 {d['tw_gap']*100:+.1f}%）"]
    hero = (f'<div style="background:{bg};border-left:8px solid {fg};border-radius:12px;padding:14px 18px"><div style="color:{fg};font-weight:800;font-size:22px">{nm}　{d["state_name"].split("（")[-1].rstrip("）") if "（" in d["state_name"] else ""}</div>'
            f'<div style="margin-top:4px">股池距 120 日線 <b>{d["pool_gap"]*100:+.1f}%</b>　大盤 <b>{d["tw_gap"]*100:+.1f}%</b>　<span style="color:#7a7467">（資料至 {d["date"]} 收盤）</span></div>')
    if d["changed"]:
        hero += f'<div style="margin-top:6px;font-weight:700">⚠ 燈號變化：{html.escape(d["prev_name"])} → {nm}</div>'
        pl.append(f"燈號變化：{d['prev_name']} → {nm}")
    if d.get("pending"):
        hero += f'<div style="margin-top:6px;font-weight:700">⏳ 進場確認中（第 {d["pending"]}/{d.get("confirm", 2)} 天）：確認完成前仍空手</div>'
        pl.append(f"進場確認中（第 {d['pending']}/{d.get('confirm', 2)} 天），仍空手")
    hero += "</div>"
    parts.append(hero)
    if d["events"]:
        li = "".join(f'<li><b style="color:{"#b03a2e" if e["kind"] == "買進" else "#2e7d32"}">{e["kind"]}</b> {e["sid"]} {html.escape(e["name"])} @ {e["px"]:,.2f}　<span style="color:#7a7467">（{e["why"]}）</span></li>' for e in d["events"])
        parts.append(card("策略模擬進出場（若要跟單，請於下一個交易日開盤下單）", f'<ul style="margin:4px 0 0 18px;padding:0">{li}</ul>', "#8a6d1f"))
        pl += [f"{e['kind']} {e['sid']} {e['name']} @ {e['px']:,.2f}（{e['why']}）" for e in d["events"]]
    if d["top3"]:
        li = "".join(f'<li>{t["sid"]} {html.escape(t["name"])}　<span style="color:#7a7467">分數 {t["score"]:.0f}</span></li>' for t in d["top3"])
        parts.append(card("本月前 3 名", f'<ol style="margin:4px 0 0 18px;padding:0">{li}</ol>' + ('<div style="color:#8c2a20;margin-top:6px">目前紅燈或進場確認期：名單僅供觀察，不進場。</div>' if (d["state"] == 0 or d.get("pending")) else "")))
        pl += ["本月前 3 名：" + "、".join(f"{t['sid']} {t['name']}" for t in d["top3"])]
    if d["tips"]:
        parts.append(card("我的持股提醒", "<ul style='margin:4px 0 0 18px;padding:0'>" + "".join(f"<li>{html.escape(t)}</li>" for t in d["tips"]) + "</ul>", "#d9a21b"))
        pl += d["tips"]
    m = d["monitor"]
    if m["level"] >= 1:
        li = "".join(f'<li>{html.escape(c["n"])}：<b>{html.escape(c["v"])}</b>　<span style="color:#7a7467">{html.escape(c["rule"])}</span></li>' for c in m["checks"] if c["l"] >= 1)
        parts.append(card(f'實盤追蹤：{html.escape(m["label"])}', f'<ul style="margin:4px 0 0 18px;padding:0">{li}</ul>', "#c0392b" if m["level"] >= 2 else "#d9a21b"))
        pl.append("實盤追蹤：" + m["label"])
    if d["stale_days"] > 4:
        parts.append(card("資料過期", f'價格資料已 {d["stale_days"]} 天未更新，請檢查 Actions。', "#c0392b"))
    return subj, "\n".join(pl), "".join(parts)


def build_test():
    t = ("<div style='background:#e6f2e3;border-left:8px solid #2e7d32;border-radius:12px;padding:14px 18px'><b>測試信：Email 通知設定成功 ✅</b>"
         "<div style='margin-top:4px'>收到這封信代表 MAIL_USER / MAIL_APP_PASSWORD / MAIL_TO 都正確。之後燈號變化、新月報、模擬進出場、實盤偏離與 Actions 失敗時，會寄信到這個信箱。</div></div>")
    return "[選股月報] 測試信：Email 通知設定成功", "測試信：Email 通知設定成功。之後燈號變化、新月報、模擬進出場、實盤偏離與 Actions 失敗時，會寄信到這個信箱。", t


try:
    subj, plain, body = build_test() if "--test" in sys.argv else build_fail() if "--fail" in sys.argv else build_alert()
except Exception as e:  # noqa
    print("組信失敗：", e)
    sys.exit(0)
link = f'<div style="margin-top:14px"><a href="{site}" style="background:#8a6d1f;color:#fff;text-decoration:none;padding:8px 16px;border-radius:20px;font-size:14px">打開完整報告</a></div>' if site else ""
htm = (f'<div style="background:#FCF8F0;padding:18px"><div style="max-width:620px;margin:0 auto;font-family:-apple-system,\'Noto Sans TC\',\'Microsoft JhengHei\',sans-serif;color:#2b2a27;line-height:1.6;font-size:15px">'
       f'<div style="font-size:12px;color:#9a7f3d;font-weight:700;letter-spacing:1px">選股月報通知</div>{body}{link}'
       f'<div style="color:#8a8473;font-size:12px;margin-top:16px">本通知為歷史統計與機械式規則的模擬結果，不是投資建議；成交價為收盤價，實際下單價格會有落差。</div></div></div>')
m = EmailMessage()
m["Subject"], m["From"], m["To"] = subj, user, os.environ.get("MAIL_TO") or user
m.set_content(plain + (f"\n\n完整報告：{site}" if site else ""))
m.add_alternative(htm, subtype="html")
host, port = os.environ.get("MAIL_SMTP", "smtp.gmail.com"), int(os.environ.get("MAIL_PORT", "465"))
try:
    with smtplib.SMTP_SSL(host, port, timeout=30) as s:
        s.login(user, pw)
        s.send_message(m)
    print("已寄出：", subj)
except Exception as e:  # noqa
    print("寄信失敗（可忽略，其他通知不受影響）：", e)
    if "--test" in sys.argv:
        sys.exit(1)
