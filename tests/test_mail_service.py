from email import policy
from email.parser import BytesParser

from app.mail_service import _message_body, extract_candidates
from app.matching import confident_match, rank_candidates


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


def test_deep_dive_extracts_non_linked_h1_and_its_story_block():
    title = "A new milestone for open-weight coding agents: the GLM-5.2 reality check"
    body = f"""
    <html><body>
      <table><tr><td><a href="https://ads.example/flow">Wispr Flow is the voice input layer for your AI workflow.</a></td></tr></table>
      <table id="story">
        <tr><td>Sunday Deep Dive</td></tr>
        <tr><td class="h1"><span>{title}</span></td></tr>
        <tr><td>
          GLM-5.2 arrived as engineering teams were reconsidering closed-model API costs.
          This paragraph belongs to the selected story and must be passed into research.
          It contains enough detail to make the enclosing table a self-contained story block.
          <a href="https://source.example/benchmark">Artificial Analysis Intelligence Index</a>
        </td></tr>
      </table>
    </body></html>
    """
    candidates = extract_candidates({"body": body})
    exact = next(item for item in candidates if item.title == title)
    assert "This paragraph belongs to the selected story" in exact.summary
    assert "Wispr Flow" not in exact.summary
    ranked = rank_candidates(title, candidates)
    assert ranked[0].title == title
    assert ranked[0].score == 1.0
    assert confident_match(ranked, .72, .08) is not None


def test_duplicate_tracking_links_do_not_make_exact_title_ambiguous():
    title = "The same AlphaSignal story title"
    body = f"""
    <html><body>
      <table><tr><td class="h1">{title}</td></tr><tr><td>{'Detailed story body. ' * 20}</td></tr></table>
      <div><a href="https://app.alphasignal.ai/c?uid=one">▸ {title}</a></div>
      <div><a href="https://app.alphasignal.ai/c?uid=two">▸ {title}</a></div>
    </body></html>
    """
    candidates = extract_candidates({"body": body})
    matches = [item for item in candidates if "same AlphaSignal story title" in item.title]
    assert len(matches) == 1
    assert len(matches[0].summary) > 200
    assert matches[0].url.startswith("https://app.alphasignal.ai/c")
