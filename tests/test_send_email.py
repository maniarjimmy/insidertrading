"""Unit tests for stdlib-only Gmail SMTP sender (send_email.py)."""

from unittest import mock

import send_email


def test_build_message_reads_files_and_includes_disclaimer(tmp_path):
    (tmp_path / "email_subject.txt").write_text(
        "Unexplained Movers Scan Report — 2026-12-29 | Exchange has queried unusual movement (1)",
        encoding="utf-8",
    )
    (tmp_path / "email_summary.txt").write_text(
        "Date: 2026-12-29\nEXCHANGE_QUERY: 1 (YESBANK)",
        encoding="utf-8",
    )
    rpt = tmp_path / "scan_2026-12-29_1430.html"
    rpt.write_text("<html>report</html>", encoding="utf-8")
    (tmp_path / "suspicious_master.csv").write_text("symbol\nYESBANK\n", encoding="utf-8")
    (tmp_path / "news_driven_master.csv").write_text("symbol\n", encoding="utf-8")

    msg = send_email.build_message(
        sender="bot@example.com",
        recipients=["user1@example.com", "user2@example.com"],
        output_dir=str(tmp_path),
        report_path=str(rpt),
    )
    assert "Exchange has queried unusual movement" in msg["Subject"]
    assert msg["From"] == "bot@example.com"
    assert msg["To"] == "user1@example.com, user2@example.com"
    body = msg.get_body(preferencelist=("plain",)).get_content()
    assert "EXCHANGE_QUERY: 1 (YESBANK)" in body
    assert send_email.DISCLAIMER in body
    names = [a.get_filename() for a in msg.iter_attachments()]
    assert names == ["scan_2026-12-29_1430.html", "suspicious_master.csv", "news_driven_master.csv"]


def test_send_report_email_uses_smtp_ssl(monkeypatch, tmp_path):
    rpt = tmp_path / "scan_2026-12-29_1430.html"
    rpt.write_text("<html>ok</html>", encoding="utf-8")
    monkeypatch.setenv("GMAIL_ADDRESS", "bot@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "secret-pw")
    monkeypatch.setenv("EMAIL_TO", "to@example.com")
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("REPORT_PATH", str(rpt))

    with mock.patch("send_email.smtplib.SMTP_SSL") as mock_smtp:
        inst = mock_smtp.return_value.__enter__.return_value
        rc = send_email.send_report_email()
        assert rc == 0
        mock_smtp.assert_called_once_with("smtp.gmail.com", 465, timeout=30)
        inst.login.assert_called_once_with("bot@example.com", "secret-pw")
        inst.send_message.assert_called_once()


def test_send_report_email_skips_when_secrets_missing(monkeypatch):
    monkeypatch.delenv("GMAIL_ADDRESS", raising=False)
    monkeypatch.delenv("GMAIL_APP_PASSWORD", raising=False)
    monkeypatch.delenv("EMAIL_TO", raising=False)
    with mock.patch("send_email.smtplib.SMTP_SSL") as mock_smtp:
        rc = send_email.send_report_email()
        assert rc == 0
        mock_smtp.assert_not_called()
