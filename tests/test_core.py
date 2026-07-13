from datetime import date

import pytest

from app.mail_service import ImapMailService, MailAccount, _message_body
from app.matching import confident_match, normalize_title, rank_candidates
from app.models import Candidate
from app.paths import ROOT, inside_root


def test_workspace_guard_accepts_child():
    assert inside_root(ROOT / "data" / "x.json").is_relative_to(ROOT)


def test_workspace_guard_rejects_parent():
    with pytest.raises(ValueError):
        inside_root(ROOT.parent / "outside.txt")


def test_title_normalization_and_ranking():
    candidates = [Candidate(title="OpenAI 发布全新 AI 模型", url="https://example.com/a"), Candidate(title="其他科技新闻", url="https://example.com/b")]
    ranked = rank_candidates("OpenAI：发布全新AI模型！", candidates)
    assert ranked[0].score > 0.9
    assert normalize_title("ＡＩ！") == "ai"


def test_ambiguous_candidates_require_input():
    ranked = [Candidate(title="A", score=.8), Candidate(title="B", score=.77)]
    assert confident_match(ranked, .72, .08) is None


def test_newsletter_date_scoring_prefers_received_day():
    target = date(2026, 7, 11)
    today = {"from":"AlphaSignal <news@example.com>", "subject":"Daily headlines", "body":"news", "received_at":"2026-07-11T08:00:00+08:00"}
    yesterday = {"from":"AlphaSignal <news@example.com>", "subject":"Daily headlines", "body":"news", "received_at":"2026-07-10T08:00:00+08:00"}
    assert ImapMailService._newsletter_score(today, target) > ImapMailService._newsletter_score(yesterday, target)


def test_alphasignal_sender_is_preferred_over_subject_compatibility():
    target = date(2026, 7, 11)
    sender_match = {"from":"AlphaSignal <news@example.com>", "subject":"Unsloth GLM-5.2 headlines", "body":"news", "received_at":"2026-07-11T08:00:00+08:00"}
    subject_only = {"from":"Newsletter <news@example.com>", "subject":"AlphaSignal", "body":"news", "received_at":"2026-07-11T08:00:00+08:00"}
    assert ImapMailService._newsletter_score(sender_match, target) > ImapMailService._newsletter_score(subject_only, target)


def test_mail_account_requires_all_credentials():
    assert MailAccount("QQ邮箱", "me@qq.com", "code", "imap.qq.com").configured
    assert not MailAccount("Gmail", "me@gmail.com", "", "imap.gmail.com").configured
