import os
import smtplib
from email.mime.text import MIMEText


def send_email(subject, body):
    user, pw, to = os.getenv("EMAIL_USER"), os.getenv("EMAIL_APP_PASSWORD"), os.getenv("EMAIL_TO")
    missing = [n for n, v in (("EMAIL_USER", user), ("EMAIL_APP_PASSWORD", pw), ("EMAIL_TO", to)) if not v]
    if missing:
        raise RuntimeError(f"Email configuration is missing: {', '.join(missing)}")
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(user, pw)
        s.send_message(msg)
    return True
