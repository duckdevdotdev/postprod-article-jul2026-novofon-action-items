from __future__ import annotations

import json
import logging
import re
from datetime import datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from bitrix24 import Bitrix24Client, Bitrix24Error, MultipleContactsFound
from config import Settings
from database import Database, utc_now_iso
from deadlines import resolve_deadline
from schemas import ActionItem, Actor, CallEvaluation, NovofonTranscriptWebhook, Severity
from yandexgpt import YandexGPTClient, YandexGPTError, YandexGPTTruncatedError

logger = logging.getLogger(__name__)

NO_ACTION_SUMMARY = "Конкретные дальнейшие действия и сроки во время разговора не согласованы"
MANUAL_CHECK_TITLE = "Разобрать звонок вручную"

MANUAL_CHECK_REASONS = {
    "manager_not_mapped": "внутренний номер менеджера не сопоставлен с Bitrix24",
    "client_not_found": "клиент не найден в CRM",
    "active_deal_not_found": "активная сделка клиента не найдена",
    "multiple_contacts": "по номеру найдено несколько контактов",
    "multiple_active_deals": "найдено несколько активных сделок",
    "crm_lookup_failed": "не удалось выполнить поиск клиента или сделки в CRM",
    "model_failed": "не удалось обработать разговор моделью",
    "model_response_truncated": "ответ модели обрезан по лимиту токенов",
    "processing_failed": "непредвиденная ошибка обработки звонка",
}

MISSED_LABELS = {
    "need_not_identified": "не выявлена потребность клиента",
    "budget_not_discussed": "не обсуждался бюджет",
    "decision_maker_not_identified": "не определён принимающий решение",
    "next_step_not_agreed": "не согласован следующий шаг",
    "deadline_not_agreed": "не согласован срок следующего шага",
}

RISK_LABELS = {
    "unanswered_objection": "возражение осталось без ответа",
    "competitor_mentioned": "упомянут конкурент",
    "client_dissatisfied": "клиент недоволен",
}

CLIENT_TASK_TITLES = {
    "send_documents": "Проверить получение документов от клиента",
    "send_contract": "Проверить получение договора от клиента",
    "clarify_details": "Проверить получение уточнений от клиента",
    "send_calculation": "Проверить получение расчёта от клиента",
    "send_proposal": "Проверить получение предложения от клиента",
    "callback": "Проверить, что клиент вышел на связь",
    "schedule_meeting": "Проверить подтверждение встречи клиентом",
    "check_client_documents": "Проверить документы клиента",
}


class ManualCheck(Exception):
    def __init__(self, reason: str, **fields: object) -> None:
        self.reason, self.fields = reason, fields
        super().__init__(reason)


def validate_action_items(items: list[ActionItem], threshold: float) -> list[ActionItem]:
    # Отбрасываем пустые, низкоуверенные и дублирующиеся договорённости до записи в CRM.
    result: list[ActionItem] = []
    seen: set[tuple[str, str, str]] = set()
    for item in items:
        if not item.title.strip() or not item.evidence.strip() or item.confidence < threshold:
            continue
        normalized = item.model_copy(update={
            "title": item.title.strip(),
            "deadline_text": item.deadline_text.strip(),
            "evidence": item.evidence.strip(),
        })
        key = (
            normalized.type.value,
            re.sub(r"\s+", " ", normalized.title.casefold()),
            re.sub(r"\s+", " ", normalized.evidence.casefold()),
        )
        if key not in seen:
            seen.add(key)
            result.append(normalized)
    return result


def task_title_for_manager(item: ActionItem) -> str:
    if item.actor != Actor.client:
        return item.title
    return CLIENT_TASK_TITLES.get(
        item.type.value,
        f"Проверить выполнение договорённости клиентом: {item.title}",
    )


def normalize_severity(evaluation: CallEvaluation, has_action_items: bool) -> Severity:
    if has_action_items:
        return evaluation.severity
    return Severity.high if evaluation.risk_signals else Severity.medium


class CallProcessor:
    def __init__(
        self,
        *,
        settings: Settings,
        database: Database,
        bitrix: Bitrix24Client,
        ai: YandexGPTClient,
    ) -> None:
        self.settings = settings
        self.db = database
        self.bitrix = bitrix
        self.ai = ai

    @staticmethod
    def normalize_phone(phone: str) -> str:
        digits = re.sub(r"\D", "", phone)
        if len(digits) == 11 and digits.startswith("8"):
            digits = "7" + digits[1:]
        return f"+{digits}" if digits else phone.strip()

    def _update_call(self, call_id: str, **fields: object) -> None:
        if not fields:
            return
        fields["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{name} = ?" for name in fields)
        self.db.execute(
            f"UPDATE calls SET {assignments} WHERE call_id = ?",
            [*fields.values(), call_id],
        )

    def process_webhook(self, payload: NovofonTranscriptWebhook) -> dict[str, object]:
        logger.info("Novofon webhook: call_id=%s", payload.call_id)
        now = utc_now_iso()
        # Повторный webhook не создаёт второй звонок благодаря UNIQUE(call_id).
        created = self.db.execute(
            """
            INSERT OR IGNORE INTO calls (
                call_id, client_phone, manager_extension, call_datetime,
                direction, transcript, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'received', ?, ?)
            """,
            (
                payload.call_id,
                self.normalize_phone(payload.client_phone),
                payload.manager_extension,
                payload.call_datetime.isoformat(),
                payload.direction.value,
                payload.transcript,
                now,
                now,
            ),
        ) == 1
        call = self.db.one("SELECT * FROM calls WHERE call_id = ?", (payload.call_id,))
        assert call is not None

        if call["status"] == "received":
            self._process_received_call(payload.call_id)
        elif call["status"] in {"crm_pending", "manual_check"}:
            self.sync_crm(payload.call_id)

        current = self.db.one("SELECT status FROM calls WHERE call_id = ?", (payload.call_id,))
        return {
            "ok": True,
            "duplicate": not created,
            "call_id": payload.call_id,
            "status": current["status"] if current else "received",
        }

    def _process_received_call(self, call_id: str) -> None:
        call = self.db.one("SELECT * FROM calls WHERE call_id = ?", (call_id,))
        if call is None or call["status"] != "received":
            return
        payload = NovofonTranscriptWebhook(
            call_id=call["call_id"],
            client_phone=call["client_phone"],
            manager_extension=call["manager_extension"],
            call_datetime=datetime.fromisoformat(call["call_datetime"]),
            direction=call["direction"],
            transcript=call["transcript"],
        )

        try:
            manager_id = self.settings.bitrix_extension_map.get(payload.manager_extension)
            if manager_id is None:
                raise ManualCheck("manager_not_mapped")

            try:
                contact_id = self.bitrix.find_contact_by_phone(payload.client_phone)
                if contact_id is None:
                    raise ManualCheck("client_not_found", manager_id=manager_id)
                deals = self.bitrix.find_active_deals(contact_id)
            except MultipleContactsFound as exc:
                raise ManualCheck(
                    "multiple_contacts", manager_id=manager_id, last_error=str(exc)
                ) from exc
            except Bitrix24Error as exc:
                logger.error("CRM lookup failed: call_id=%s error=%s", call_id, exc)
                raise ManualCheck(
                    "crm_lookup_failed", manager_id=manager_id, last_error=str(exc)
                ) from exc

            if not deals:
                raise ManualCheck(
                    "active_deal_not_found", manager_id=manager_id, contact_id=contact_id
                )
            if len(deals) > 1:
                raise ManualCheck(
                    "multiple_active_deals", manager_id=manager_id, contact_id=contact_id
                )
            deal = deals[0]
            deal_id = int(deal["id"])

            # Модель вызывается только после однозначного поиска клиента и активной сделки.
            try:
                extraction = self.ai.extract_action_items(payload.transcript)
                evaluation = self.ai.evaluate_call(payload.transcript)
            except YandexGPTTruncatedError as exc:
                raise ManualCheck(
                    "model_response_truncated",
                    manager_id=manager_id,
                    contact_id=contact_id,
                    deal_id=deal_id,
                    deal_title=deal.get("title"),
                    last_error=str(exc),
                ) from exc
            except YandexGPTError as exc:
                logger.error("Model failed: call_id=%s error=%s", call_id, exc)
                raise ManualCheck(
                    "model_failed",
                    manager_id=manager_id,
                    contact_id=contact_id,
                    deal_id=deal_id,
                    deal_title=deal.get("title"),
                    last_error=str(exc),
                ) from exc

            items = validate_action_items(
                extraction.action_items, self.settings.confidence_threshold
            )
            severity = normalize_severity(evaluation, bool(items))
            timestamp = utc_now_iso()
            for index, item in enumerate(items):
                # Календарный дедлайн вычисляется детерминированным кодом, а не моделью.
                deadline = resolve_deadline(
                    deadline_text=item.deadline_text,
                    action_type=item.type,
                    call_datetime=payload.call_datetime,
                    now=datetime.now(timezone.utc),
                    timezone_name=self.settings.business_timezone,
                )
                self.db.execute(
                    """
                    INSERT OR IGNORE INTO action_tasks (
                        call_id, item_index, action_type, original_title, crm_title,
                        actor, deadline_text, deadline_at, deadline_source, evidence,
                        confidence, responsible_id, manual_check_reason, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        call_id,
                        index,
                        item.type.value,
                        item.title,
                        task_title_for_manager(item),
                        item.actor.value,
                        item.deadline_text,
                        deadline.deadline.isoformat() if deadline.deadline else None,
                        deadline.source,
                        item.evidence,
                        item.confidence,
                        manager_id,
                        deadline.manual_check_reason,
                        timestamp,
                        timestamp,
                    ),
                )

            summary = extraction.summary.strip() if items else NO_ACTION_SUMMARY
            self._update_call(
                call_id,
                manager_id=manager_id,
                contact_id=contact_id,
                deal_id=deal_id,
                deal_title=deal.get("title"),
                summary=summary or NO_ACTION_SUMMARY,
                extraction_json=json.dumps(
                    {
                        "raw": extraction.model_dump(mode="json"),
                        "validated_action_items": [item.model_dump(mode="json") for item in items],
                    },
                    ensure_ascii=False,
                ),
                evaluation_json=evaluation.model_dump_json(),
                severity=severity.value,
                no_action_items=int(not items),
                status="crm_pending",
                manual_check_reason=None,
                last_error=None,
                analysis_completed_at=timestamp,
            )
        except ManualCheck as exc:
            self._save_manual_check(call, exc)
        except Exception as exc:
            # Важно: непредвиденная ошибка не должна оставлять звонок в received и запускать платный цикл повторно.
            logger.exception("Unexpected processing failure: call_id=%s", call_id)
            self._save_manual_check(
                call, ManualCheck("processing_failed", last_error=str(exc))
            )

        self.sync_crm(call_id)
        final = self.db.one("SELECT status, severity FROM calls WHERE call_id = ?", (call_id,))
        logger.info(
            "Call processed: call_id=%s status=%s severity=%s",
            call_id,
            final["status"] if final else "unknown",
            final["severity"] if final else None,
        )

    def _save_manual_check(self, call: Any, exc: ManualCheck) -> None:
        # Любая ручная проверка фиксируется не только в БД, но и отдельной задачей в Bitrix24.
        fields = dict(exc.fields)
        manager_id = fields.get("manager_id")
        responsible_id = (
            self.settings.bitrix_leader_id
            if exc.reason in {"client_not_found", "manager_not_mapped"}
            else int(manager_id or self.settings.bitrix_leader_id)
        )
        timestamp = utc_now_iso()
        self.db.execute(
            """
            INSERT OR IGNORE INTO action_tasks (
                call_id, item_index, action_type, original_title, crm_title, actor,
                deadline_text, deadline_source, evidence, confidence, responsible_id,
                manual_check_reason, created_at, updated_at
            ) VALUES (?, -1, 'manual_check', ?, ?, 'unknown', '', 'manual_check', '', 1, ?, ?, ?, ?)
            """,
            (
                call["call_id"],
                MANUAL_CHECK_TITLE,
                MANUAL_CHECK_TITLE,
                responsible_id,
                exc.reason,
                timestamp,
                timestamp,
            ),
        )
        self._update_call(
            call["call_id"],
            status="manual_check",
            manual_check_reason=exc.reason,
            last_error=fields.pop("last_error", None),
            **fields,
        )

    def sync_crm(self, call_id: str) -> None:
        call = self.db.one("SELECT * FROM calls WHERE call_id = ?", (call_id,))
        if call is None:
            return
        tasks = [dict(row) for row in self.db.query(
            "SELECT * FROM action_tasks WHERE call_id = ? ORDER BY item_index", (call_id,)
        )]
        errors: list[str] = []

        for task in tasks:
            if task["status"] == "created":
                continue
            try:
                manual_deadline = task["deadline_source"] == "manual_check"
                title = f"[Ручная проверка срока] {task['crm_title']}" if manual_deadline and task["action_type"] != "manual_check" else task["crm_title"]
                description = (
                    self._manual_check_description(call)
                    if task["action_type"] == "manual_check"
                    else self._task_description(call, task, manual_deadline)
                )
                task_id = self.bitrix.create_task(
                    title=title,
                    description=description,
                    responsible_id=int(task["responsible_id"]),
                    deal_id=int(call["deal_id"]) if call["deal_id"] else None,
                    deadline=datetime.fromisoformat(task["deadline_at"]) if task["deadline_at"] else None,
                )
                task.update(status="created", crm_task_id=task_id, last_error=None)
            except Bitrix24Error as exc:
                logger.error("CRM task failed: call_id=%s error=%s", call_id, exc)
                task.update(status="failed", last_error=str(exc))
                errors.append(str(exc))
            self.db.execute(
                "UPDATE action_tasks SET status = ?, crm_task_id = ?, last_error = ?, updated_at = ? WHERE id = ?",
                (task["status"], task["crm_task_id"], task["last_error"], utc_now_iso(), task["id"]),
            )

        if call["status"] == "manual_check":
            self._update_call(call_id, last_error="; ".join(errors) or call["last_error"])
            return

        updates: dict[str, object] = {}
        signal_sent = bool(call["signal_sent"])
        timeline_id = call["timeline_id"]
        all_tasks_created = all(task["status"] == "created" for task in tasks)

        if not signal_sent:
            try:
                updates.update(self._deliver_signal(call, tasks))
                signal_sent = True
            except Bitrix24Error as exc:
                logger.error("CRM signal failed: call_id=%s error=%s", call_id, exc)
                errors.append(str(exc))

        if all_tasks_created and not timeline_id:
            try:
                timeline_id = self.bitrix.add_timeline_comment(
                    int(call["deal_id"]), self._timeline_comment(call, tasks)
                )
                updates["timeline_id"] = timeline_id
            except Bitrix24Error as exc:
                logger.error("CRM timeline failed: call_id=%s error=%s", call_id, exc)
                errors.append(str(exc))

        updates["status"] = (
            "completed"
            if not errors and all_tasks_created and signal_sent and timeline_id
            else "crm_pending"
        )
        updates["last_error"] = "; ".join(errors) or None
        self._update_call(call_id, **updates)

    def _deliver_signal(self, call: Any, tasks: list[dict[str, Any]]) -> dict[str, object]:
        # Канал уведомления зависит от severity: задача руководителю, маркер сделки или только дайджест.
        severity = Severity(call["severity"])
        evaluation = CallEvaluation.model_validate_json(call["evaluation_json"])
        deal_id = int(call["deal_id"])
        if severity == Severity.high:
            quote = next(
                (risk.evidence for risk in evaluation.risk_signals if risk.evidence.strip()),
                next((task["evidence"] for task in tasks if task["evidence"]), "Цитата отсутствует"),
            )
            missed = "\n".join(
                f"- {MISSED_LABELS[item.value]}" for item in evaluation.missed_key_points
            ) or "- не выявлены"
            task_id = self.bitrix.create_task(
                title=f"Проверить звонок по сделке #{deal_id}",
                description=(
                    f"Звонок требует внимания.\n\nПропущенные моменты:\n{missed}"
                    f"\n\nЦитата:\n{quote}\n\nСделка: {self.bitrix.deal_url(deal_id)}"
                ),
                responsible_id=self.settings.bitrix_leader_id,
                deal_id=deal_id,
            )
            return {"signal_sent": 1, "signal_method": "bitrix_task_to_leader", "signal_task_id": task_id}
        if severity == Severity.medium:
            self.bitrix.mark_deal_signal(deal_id, "medium")
            return {"signal_sent": 1, "signal_method": "deal_marker_and_timeline"}
        return {"signal_sent": 1, "signal_method": "digest_only"}

    def _manual_check_description(self, call: Any) -> str:
        reason = call["manual_check_reason"]
        lines = [
            f"Причина ручной проверки: {MANUAL_CHECK_REASONS.get(reason, reason)} ({reason})",
            f"Идентификатор звонка: {call['call_id']}",
            f"Номер клиента: {call['client_phone']}",
            f"Внутренний номер менеджера: {call['manager_extension']}",
            f"Дата и время звонка: {call['call_datetime']}",
        ]
        if call["deal_id"]:
            lines.append(f"Сделка: {self.bitrix.deal_url(int(call['deal_id']))}")
        lines.append(f"Расшифровка:\n{call['transcript']}")
        return "\n\n".join(lines)

    def _task_description(self, call: Any, task: dict[str, Any], manual_deadline: bool) -> str:
        lines = [
            f"Краткое содержание разговора: {call['summary']}",
            f"Подтверждающая цитата: «{task['evidence']}»",
            f"Номер клиента: {call['client_phone']}",
            f"Сделка: {self.bitrix.deal_url(int(call['deal_id']))}",
            f"Срок из разговора: {task['deadline_text'] or 'не назван'}",
        ]
        if manual_deadline:
            lines.extend([
                f"Причина ручной проверки: {task['manual_check_reason']}",
                "Календарный дедлайн автоматически не назначен.",
            ])
        return "\n\n".join(lines)

    def _timeline_comment(self, call: Any, tasks: list[dict[str, Any]]) -> str:
        evaluation = CallEvaluation.model_validate_json(call["evaluation_json"])
        lines = [
            "Речевая аналитика после звонка",
            f"Сводка: {call['summary']}",
            f"Уровень сигнала: {call['severity']}",
        ]
        if call["no_action_items"]:
            lines.append(NO_ACTION_SUMMARY + ".")
        else:
            lines.append("Созданные задачи:")
            lines.extend(f"- {task['crm_title']} — Bitrix24 #{task['crm_task_id']}" for task in tasks)
        if evaluation.missed_key_points:
            lines.append("Пропущенные моменты:")
            lines.extend(f"- {MISSED_LABELS[item.value]}" for item in evaluation.missed_key_points)
        if evaluation.risk_signals:
            lines.append("Риск-сигналы:")
            lines.extend(
                f"- {RISK_LABELS[risk.type.value]}: {risk.description}; «{risk.evidence}»"
                for risk in evaluation.risk_signals
            )
        return "\n".join(lines)

    def retry_pending_crm(self, limit: int = 100) -> dict[str, int]:
        # Планировщик повторяет незавершённые операции без повторной обработки completed-звонков.
        rows = self.db.query(
            """
            SELECT DISTINCT c.* FROM calls c
            LEFT JOIN action_tasks t ON t.call_id = c.call_id
            WHERE c.status IN ('received', 'crm_pending')
               OR (c.status = 'manual_check' AND t.status != 'created')
            ORDER BY c.updated_at LIMIT ?
            """,
            (limit,),
        )
        completed = 0
        for call in rows:
            try:
                if call["status"] == "received":
                    self._process_received_call(call["call_id"])
                else:
                    self.sync_crm(call["call_id"])
                current = self.db.one("SELECT status FROM calls WHERE call_id = ?", (call["call_id"],))
                completed += int(bool(current and current["status"] == "completed"))
            except Exception:
                logger.exception("CRM retry failed: call_id=%s", call["call_id"])
        return {"checked": len(rows), "completed": completed, "pending": len(rows) - completed}

    def send_end_of_shift_digest(self, digest_date: str | None = None) -> dict[str, object]:
        tz = ZoneInfo(self.settings.business_timezone)
        target_date = datetime.now(tz).date() if digest_date is None else datetime.fromisoformat(digest_date).date()
        start = datetime.combine(target_date, time.min, tzinfo=tz).astimezone(timezone.utc)
        end = start + timedelta(days=1)
        rows = self.db.query(
            """
            SELECT * FROM calls
            WHERE datetime(call_datetime) >= datetime(?)
              AND datetime(call_datetime) < datetime(?)
            """,
            (start.isoformat(), end.isoformat()),
        )
        manual = [row for row in rows if row["status"] == "manual_check"]
        unprocessed = [row for row in rows if row["status"] == "received"]
        without_steps = [row for row in rows if row["analysis_completed_at"] and row["no_action_items"]]
        with_missed = [
            row for row in rows
            if row["evaluation_json"] and CallEvaluation.model_validate_json(row["evaluation_json"]).missed_key_points
        ]
        links = list(dict.fromkeys(
            self.bitrix.deal_url(int(row["deal_id"])) for row in rows if row["deal_id"]
        ))
        description = "\n".join([
            f"Дайджест звонков за {target_date.strftime('%d.%m.%Y')}",
            f"Без согласованных следующих шагов: {len(without_steps)}",
            f"С пропущенными ключевыми моментами: {len(with_missed)}",
            f"На ручной проверке: {len(manual)}",
            f"Не обработано: {len(unprocessed)}",
            "",
            "Сделки:",
            *(f"- {link}" for link in links),
            *([] if links else ["- нет"]),
        ])
        task_id = self.bitrix.create_task(
            title=f"Дайджест звонков за {target_date.strftime('%d.%m.%Y')}",
            description=description,
            responsible_id=self.settings.bitrix_leader_id,
        )
        return {
            "ok": True,
            "date": target_date.isoformat(),
            "calls": len(rows),
            "without_next_steps": len(without_steps),
            "with_missed_points": len(with_missed),
            "manual_checks": len(manual),
            "unprocessed": len(unprocessed),
            "task_id": task_id,
        }
