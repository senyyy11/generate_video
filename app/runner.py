from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from app.config import Settings
from app.db import Database
from app.mail_service import ImapMailService, MailAccount, extract_candidates
from app.matching import confident_match, rank_candidates
from app.output import result_folder, write_result
from app.paths import ROOT
from app.research_service import ResearchService, result_document

logger = logging.getLogger("alphasignal")


class TaskRunner:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="research")

    def submit(self, task_id: str) -> None:
        self.pool.submit(self._run, task_id)

    def _run(self, task_id: str) -> None:
        try:
            task = self.db.get(task_id)
            if not task:
                return
            self.db.update(task_id, status="running", stage="locating_email", progress=10)
            email, match, ranked, attempts = self._find_in_mailboxes(task)
            if match is None:
                candidates = [item.model_dump(mode="json") for item in ranked[:5]]
                self.db.update(
                    task_id,
                    status="needs_input",
                    stage="ambiguous_match",
                    progress=35,
                    error="QQ 邮箱和 Gmail 均无法高置信度确定新闻条目。" + (f" 检查结果：{'；'.join(attempts)}" if attempts else ""),
                    candidates_json=json.dumps(candidates, ensure_ascii=False),
                )
                return
            self.db.update(task_id, stage="web_research", progress=55)
            research = ResearchService(
                self.settings.openrouter_api_key,
                self.settings.openrouter_model,
                self.settings.openrouter_base_url,
            ).research(
                task["requested_title"], match, artifact_dir=result_folder(task)
            )
            self.db.update(task_id, stage="validating", progress=85)
            document = result_document(task, email, match, research)
            markdown_path, json_path = write_result(document, research.markdown)
            self.db.update(
                task_id,
                status="completed",
                stage="completed",
                progress=100,
                summary=research.content.one_sentence_summary,
                markdown_path=str(markdown_path.relative_to(ROOT)),
                json_path=str(json_path.relative_to(ROOT)),
                workflow_stage="document_ready",
                video_status="not_started",
                video_progress=0,
            )
        except Exception as exc:
            logger.exception("Research task %s failed: %s", task_id, type(exc).__name__)
            error = str(exc)
            failed_task = self.db.get(task_id)
            if failed_task:
                folder = result_folder(failed_task)
                raw_files = [
                    path for path in (
                        folder / "research_response_raw.json",
                    ) if path.exists()
                ]
                if raw_files:
                    relative = "、".join(str(path.relative_to(ROOT)) for path in raw_files)
                    error += f" 原始付费响应已保存在：{relative}"
            self.db.update(task_id, status="failed", stage="failed", progress=100, error=error[:1000])

    def _find_in_mailboxes(self, task: dict):
        accounts = [
            MailAccount("QQ邮箱", self.settings.qq_mail_address, self.settings.qq_mail_app_password, self.settings.qq_mail_imap_host, self.settings.qq_mail_imap_port),
            MailAccount("Gmail", self.settings.gmail_address, self.settings.gmail_app_password, self.settings.gmail_imap_host, self.settings.gmail_imap_port),
        ]
        all_candidates = []
        attempts: list[str] = []
        configured = [account for account in accounts if account.configured]
        if not configured:
            raise RuntimeError("尚未配置邮箱，请在 secrets/.env 中填写 QQ 邮箱授权码，并可选填写 Gmail 应用专用密码。")
        for index, account in enumerate(configured):
            if index:
                self.db.update(task["id"], stage="fallback_gmail", progress=25)
            try:
                email = ImapMailService(account, self.settings.alphasignal_from).find_newsletter(date.fromisoformat(task["requested_date"]))
                self.db.update(task["id"], stage="matching_title", progress=35)
                ranked = rank_candidates(task["requested_title"], extract_candidates(email))
                all_candidates.extend(ranked)
                match = confident_match(ranked, self.settings.match_confidence_threshold, self.settings.match_margin_threshold)
                if match is not None:
                    return email, match, ranked, attempts
                attempts.append(f"{account.name} 未匹配到题目")
            except Exception as exc:
                logger.warning("Mailbox fallback from %s due to %s", account.name, type(exc).__name__)
                attempts.append(f"{account.name}：{str(exc)[:180]}")
        ranked_all = sorted(all_candidates, key=lambda item: item.score, reverse=True)
        return None, None, ranked_all, attempts
