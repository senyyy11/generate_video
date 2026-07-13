from email import policy
from email.parser import BytesParser

from app.mail_service import _message_body, extract_candidates


def test_html_message_candidate_extraction():
    raw = b"""From: AlphaSignal <news@example.com>\r
Subject: AlphaSignal Daily\r
Date: Sat, 11 Jul 2026 08:00:00 +0800\r
MIME-Version: 1.0\r
Content-Type: text/html; charset=utf-8\r
\r
<html><body><article><a href=\"https://example.com/story\">OpenAI launches a new research model</a><p>A useful summary.</p></article><footer><a href=\"https://example.com/unsubscribe\">Unsubscribe now</a></footer></body></html>
"""
    message = BytesParser(policy=policy.default).parsebytes(raw)
    body = _message_body(message)
    candidates = extract_candidates({"body": body})
    assert len(candidates) == 1
    assert candidates[0].url == "https://example.com/story"


def test_plain_text_message_body():
    raw = b"Content-Type: text/plain; charset=utf-8\r\n\r\nHello AlphaSignal"
    message = BytesParser(policy=policy.default).parsebytes(raw)
    assert _message_body(message) == "Hello AlphaSignal"
