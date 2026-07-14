from __future__ import annotations

import email
import html
import imaplib
import re
import ssl
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.message import Message
from email.policy import default
from email.utils import parsedate_to_datetime
from typing import Any

from bs4 import BeautifulSoup

from app.models import Candidate


class MailError(RuntimeError):
    pass


BEIJING_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")


class MailNotConfigured(MailError):
    pass


@dataclass(frozen=True)
class MailAccount:
    name: str
    address: str
    password: str
    host: str
    port: int = 993

    @property
    def configured(self) -> bool:
        return bool(self.address.strip() and self.password.strip() and self.host.strip())


class ImapMailService:
    """Read-only IMAP client. It never changes flags or mailbox state."""

    def __init__(self, account: MailAccount, sender_marker: str):
        self.account = account
        self.sender_marker = sender_marker.casefold().strip()

    def find_newsletter(self, target: date) -> dict[str, Any]:
        if not self.account.configured:
            raise MailNotConfigured(f"{self.account.name} 邮箱尚未配置。")
        messages: list[dict[str, Any]] = []
        client: imaplib.IMAP4_SSL | None = None
        try:
            context = ssl.create_default_context()
            client = imaplib.IMAP4_SSL(self.account.host, self.account.port, ssl_context=context, timeout=30)
            client.login(self.account.address, self.account.password)
            status, _ = client.select("INBOX", readonly=True)
            if status != "OK":
                raise MailError(f"{self.account.name} 无法以只读方式打开收件箱。")
            since = (target - timedelta(days=1)).strftime("%d-%b-%Y")
            before = (target + timedelta(days=2)).strftime("%d-%b-%Y")
            status, data = client.search(None, "SINCE", since, "BEFORE", before)
            if status != "OK":
                raise MailError(f"{self.account.name} 邮件搜索失败。")
            ids = data[0].split()[-50:]
            for message_id in reversed(ids):
                status, parts = client.fetch(message_id, "(BODY.PEEK[])")
                if status != "OK":
                    continue
                raw = next((part[1] for part in parts if isinstance(part, tuple)), None)
                if raw:
                    parsed = self._parse_message(message_id.decode("ascii", "replace"), raw)
                    # Mail clients show the sender display name in a separate
                    # column. AlphaSignal is normally that sender name, while the
                    # actual Subject contains the day's lead-story headlines.
                    sender_or_subject = f'{parsed["from"]} {parsed["subject"]}'.casefold()
                    if self.sender_marker in sender_or_subject:
                        messages.append(parsed)
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as exc:
            raise MailError(f"{self.account.name} IMAP 连接或认证失败：{type(exc).__name__}") from exc
        finally:
            if client is not None:
                try:
                    client.logout()
                except (imaplib.IMAP4.error, OSError):
                    pass
        ranked = sorted(messages, key=lambda item: self._newsletter_score(item, target), reverse=True)
        if not ranked or self._newsletter_score(ranked[0], target) < 3:
            raise LookupError(f"{self.account.name} 未找到与 {target.isoformat()} 对应的 AlphaSignal 邮件。")
        if len(ranked) > 1 and self._newsletter_score(ranked[0], target) == self._newsletter_score(ranked[1], target):
            subjects = "、".join(item["subject"] for item in ranked[:3])
            raise LookupError(f"{self.account.name} 找到多封同等可能的邮件：{subjects}")
        return ranked[0]

    def _parse_message(self, message_id: str, raw: bytes) -> dict[str, Any]:
        message = email.message_from_bytes(raw, policy=default)
        received = _message_datetime(message)
        return {
            "id": message_id,
            "provider": self.account.name,
            "subject": _decode(message.get("Subject", "")),
            "from": _decode(message.get("From", "")),
            "received_at": received.astimezone(BEIJING_TZ).isoformat(),
            "body": _message_body(message),
        }

    @staticmethod
    def _newsletter_score(message: dict[str, Any], target: date) -> int:
        haystack = f'{message["subject"]}\n{message["body"]}'.casefold()
        sender = message.get("from", "").strip().casefold()
        subject = message["subject"].strip().casefold()
        score = 6 if "alphasignal" in sender else (3 if "alphasignal" in subject else 0)
        if datetime.fromisoformat(message["received_at"]).date() == target:
            score += 4
        patterns = {target.isoformat(), target.strftime("%B %d, %Y").casefold(), target.strftime("%b %d, %Y").casefold()}
        if any(pattern.casefold() in haystack for pattern in patterns):
            score += 5
        return score


def _decode(value: str) -> str:
    try:
        return str(make_header(decode_header(value)))
    except (LookupError, UnicodeError):
        return value


def _message_datetime(message: Message) -> datetime:
    try:
        value = parsedate_to_datetime(message.get("Date", ""))
    except (TypeError, ValueError):
        value = datetime.now(timezone.utc)
    if value is None:
        value = datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def _message_body(message: Message) -> str:
    html_parts: list[str] = []
    text_parts: list[str] = []
    parts = message.walk() if message.is_multipart() else [message]
    for part in parts:
        content_type = part.get_content_type()
        disposition = part.get_content_disposition()
        if disposition == "attachment" or content_type not in {"text/html", "text/plain"}:
            continue
        try:
            content = part.get_content()
        except (LookupError, UnicodeError):
            payload = part.get_payload(decode=True) or b""
            content = payload.decode(part.get_content_charset() or "utf-8", "replace")
        (html_parts if content_type == "text/html" else text_parts).append(str(content))
    return "\n".join(html_parts or text_parts)


def extract_candidates(message: dict[str, Any]) -> list[Candidate]:
    body = message["body"]
    candidates: list[Candidate] = []
    if "<" in body and ">" in body:
        soup = BeautifulSoup(body, "html.parser")
        for unwanted in soup.select("footer, nav, [class*=unsubscribe], [class*=sponsor], [class*=advert]"):
            unwanted.decompose()

        # AlphaSignal's Deep Dive template renders the actual story title as
        # <td class="h1"><span>...</span></td>; it is deliberately not a
        # hyperlink. Extract prominent headings first and attach the text from
        # their nearest self-contained story block. Link-only extraction would
        # otherwise mistake inline citations and advertisements for stories.
        for heading in soup.select("td.h1, h1, h2, h3, [role=heading]"):
            title = " ".join(heading.get_text(" ", strip=True).split())
            if not _valid_story_title(title):
                continue
            container = _nearest_story_container(heading, title)
            summary = " ".join(container.get_text(" ", strip=True).split())
            heading_link = heading.find("a", href=True)
            url = html.unescape(heading_link["href"]) if heading_link else ""
            candidates.append(Candidate(title=title, summary=summary[:16000], url=url))

        # Other AlphaSignal templates use linked story titles. Keep these as a
        # compatibility fallback, but they no longer have to carry Deep Dive.
        for link in soup.find_all("a", href=True):
            title = " ".join(link.get_text(" ", strip=True).split())
            href = html.unescape(link["href"])
            if _valid_story_link(title, href):
                parent = link.find_parent(["article", "li", "tr", "div", "p"])
                summary = " ".join(parent.get_text(" ", strip=True).split()) if parent else ""
                candidates.append(Candidate(title=title, summary=summary[:1200], url=href))
    else:
        pattern = re.compile(r"(?P<title>[^\n]{8,180})\s*\n(?P<url>https?://\S+)")
        for match in pattern.finditer(body):
            candidates.append(Candidate(title=match["title"].strip(), url=match["url"].rstrip(").,>")))
    deduped: dict[str, Candidate] = {}
    for item in candidates:
        key = _candidate_title_key(item.title)
        existing = deduped.get(key)
        if existing is None:
            deduped[key] = item
            continue
        # Responsive email markup may repeat the same story with different
        # tracking URLs, while a separate "▸ title" link points to the full
        # heading block. Keep the richest body and borrow the URL if needed.
        richer = item if len(item.summary) > len(existing.summary) else existing
        url = richer.url or item.url or existing.url
        deduped[key] = richer.model_copy(update={"url": url})
    return list(deduped.values())


def _nearest_story_container(heading: Any, title: str) -> Any:
    """Find the smallest ancestor that includes meaningful story body text."""
    minimum_length = len(title) + 120
    fallback = heading
    for parent in heading.parents:
        if getattr(parent, "name", None) not in {"article", "table", "td", "li", "div", "section"}:
            continue
        fallback = parent
        text = " ".join(parent.get_text(" ", strip=True).split())
        if len(text) >= minimum_length:
            return parent
    return fallback


def _candidate_title_key(title: str) -> str:
    value = html.unescape(title).strip()
    value = re.sub(r"^(?:(?:[▸►▶•·→]+)|(?:\d{1,2}[.)]))\s*", "", value)
    value = re.sub(r"[^\w\u4e00-\u9fff]+", " ", value.casefold(), flags=re.UNICODE)
    return " ".join(value.split())


def _valid_story_title(title: str) -> bool:
    if len(title) < 8 or len(title) > 500:
        return False
    blocked = (
        "unsubscribe", "manage preferences", "view in browser", "privacy", "advertise", "subscribe",
        "signup", "work with us", "follow on x", "awesome decent not great",
    )
    return not any(term in title.casefold() for term in blocked)


def _valid_story_link(title: str, href: str) -> bool:
    if not _valid_story_title(title) or not href.startswith(("http://", "https://")):
        return False
    return True
