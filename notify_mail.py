"""用 SMTP 寄出 docs/alert.md（燈號變化 / 新月報時）。需要 Secrets：MAIL_USER、MAIL_APP_PASSWORD；MAIL_TO 可省略（預設寄給自己）。
Gmail：開啟兩步驟驗證後，到 Google 帳戶建立「應用程式密碼」(16 碼) 當作 MAIL_APP_PASSWORD。"""
import os
import smtplib
import sys
from email.message import EmailMessage
from pathlib import Path

user, pw = os.environ.get("MAIL_USER", ""), os.environ.get("MAIL_APP_PASSWORD", "")
if not user or not pw:
    print("未設定 MAIL_USER / MAIL_APP_PASSWORD，略過寄信")
    sys.exit(0)
d = Path(os.environ.get("DOCS", "docs"))
body = (d / "alert.md").read_text(encoding="utf-8")
title = (d / "alert_title.txt").read_text(encoding="utf-8").strip() or "月報通知"
repo = os.environ.get("GITHUB_REPOSITORY", "")
if repo and "/" in repo:
    o, r = repo.split("/", 1)
    body += f"\n\n完整報告：https://{o}.github.io/{r}/\n"
m = EmailMessage()
m["Subject"], m["From"], m["To"] = f"[選股月報] {title}", user, os.environ.get("MAIL_TO") or user
m.set_content(body.replace("**", "").replace("## ", "").replace("### ", ""))
host, port = os.environ.get("MAIL_SMTP", "smtp.gmail.com"), int(os.environ.get("MAIL_PORT", "465"))
try:
    with smtplib.SMTP_SSL(host, port, timeout=30) as s:
        s.login(user, pw)
        s.send_message(m)
    print("已寄出：", m["Subject"])
except Exception as e:  # 寄信失敗不應讓整個流程失敗
    print("寄信失敗（可忽略，其他通知不受影響）：", e)
