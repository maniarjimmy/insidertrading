"""
Stdlib-only email sender for Unexplained Movers Scanner (replaces third-party send-mail action).
Uses existing GitHub Secrets via environment variables:
  - GMAIL_ADDRESS
  - GMAIL_APP_PASSWORD
  - EMAIL_TO (single address or comma-separated list)
  - REPORT_PATH (optional path to latest HTML report)
Reads output/email_subject.txt and output/email_summary.txt when present,
attaches the HTML report plus cumulative master CSVs, and always includes the disclaimer footer.
"""

from email.message import EmailMessage
import glob
import mimetypes
import os
import smtplib
import sys
from datetime import datetime, timezone
from typing import List, Optional

DISCLAIMER = "Disclaimer: Statistical screen only. Not evidence of wrongdoing. Not investment advice."


def _read_text_if_exists(path: str) -> str:
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as fp:
            return fp.read().strip()
    return ""


def build_message(
    sender: str,
    recipients: List[str],
    output_dir: str = "output",
    report_path: Optional[str] = None,
    repo_name: str = "",
) -> EmailMessage:
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    default_subject = f"Unexplained Movers Scan Report — {repo_name + ' — ' if repo_name else ''}{today_utc}"
    subject = _read_text_if_exists(os.path.join(output_dir, "email_subject.txt")) or default_subject
    summary = _read_text_if_exists(os.path.join(output_dir, "email_summary.txt")) or (
        "Today's 14:30 IST Unexplained Movers scan and outcome tracker have completed."
    )

    body = (
        "Hi,\n\n"
        f"{summary}\n\n"
        "Please find attached:\n"
        "- HTML scan report (EXCHANGE_QUERY / NONE / UNCLEAR / CATALYST)\n"
        "- Unexplained movers master CSV (cumulative)\n"
        "- Catalyst-explained movers master CSV (cumulative)\n\n"
        f"{DISCLAIMER}\n\n"
        "— Unexplained Movers Bot\n"
    )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.set_content(body)

    if not report_path:
        candidates = sorted(glob.glob(os.path.join(output_dir, "scan_*.html")), key=os.path.getmtime, reverse=True)
        report_path = candidates[0] if candidates else None

    attachments = []
    if report_path and os.path.isfile(report_path):
        attachments.append(report_path)
    for csv_name in ("suspicious_master.csv", "news_driven_master.csv"):
        cp = os.path.join(output_dir, csv_name)
        if os.path.isfile(cp):
            attachments.append(cp)

    for fpath in attachments:
        ctype, _ = mimetypes.guess_type(fpath)
        if ctype is None:
            ctype = "application/octet-stream"
        maintype, subtype = ctype.split("/", 1)
        with open(fpath, "rb") as fp:
            msg.add_attachment(
                fp.read(),
                maintype=maintype,
                subtype=subtype,
                filename=os.path.basename(fpath),
            )

    return msg


def send_report_email() -> int:
    sender = (os.environ.get("GMAIL_ADDRESS") or "").strip()
    password = (os.environ.get("GMAIL_APP_PASSWORD") or "").strip()
    to_raw = (os.environ.get("EMAIL_TO") or "").strip()
    if not sender or not password or not to_raw:
        print("[Email] Skipping email: GMAIL_ADDRESS, GMAIL_APP_PASSWORD, or EMAIL_TO not set.")
        return 0

    recipients = [addr.strip() for addr in to_raw.split(",") if addr.strip()]
    if not recipients:
        print("[Email] Skipping email: no valid recipients in EMAIL_TO.")
        return 0

    output_dir = os.environ.get("OUTPUT_DIR", "output")
    report_path = (os.environ.get("REPORT_PATH") or "").strip() or None
    repo_name = (os.environ.get("GITHUB_REPOSITORY") or "").strip()

    msg = build_message(
        sender=sender,
        recipients=recipients,
        output_dir=output_dir,
        report_path=report_path,
        repo_name=repo_name,
    )

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(sender, password)
        smtp.send_message(msg)

    print(f"[Email] Sent '{msg['Subject']}' to {', '.join(recipients)} ({len(list(msg.iter_attachments()))} attachments).")
    return 0


if __name__ == "__main__":
    sys.exit(send_report_email())
