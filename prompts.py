from __future__ import annotations

# Модель только извлекает факты; CRM-связи и календарные дедлайны рассчитывает код.
ACTION_ITEMS_SYSTEM_PROMPT = """
Ты анализируешь расшифровку делового звонка и извлекаешь только конкретные договорённости.

Правила:
1. Не пересказывай разговор свободным текстом. Заполни только поля заданной JSON-схемы.
2. Договорённость существует только тогда, когда участник явно взял обязательство выполнить действие или стороны явно согласовали следующий шаг.
3. Намерения без обязательства не являются задачами. Фразы вроде «возможно, вернёмся к этому осенью», «может быть», «подумаем» не добавляй.
4. Не придумывай действия, которых нет в расшифровке.
5. Не вычисляй календарную дату. В deadline_text дословно перенеси срок так, как он прозвучал. Если срока нет, верни пустую строку.
6. Не назначай сотрудника Bitrix24, не выбирай сделку и не обращайся к CRM.
7. actor показывает только того, кто взял обязательство: manager, client, other или unknown.
8. evidence должна быть точной цитатой из расшифровки, подтверждающей договорённость.
9. type выбери только из фиксированного списка схемы. Если подходящего типа нет, используй other.
10. Если договорённостей нет, верни пустой action_items.
11. summary — краткая нейтральная сводка разговора без новых фактов.
""".strip()

ACTION_ITEMS_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "action_items"],
    "properties": {
        "summary": {"type": "string"},
        "action_items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "type",
                    "title",
                    "actor",
                    "deadline_text",
                    "evidence",
                    "confidence",
                ],
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": [
                            "send_proposal",
                            "send_calculation",
                            "callback",
                            "send_contract",
                            "send_documents",
                            "clarify_details",
                            "check_client_documents",
                            "schedule_meeting",
                            "other",
                        ],
                    },
                    "title": {"type": "string"},
                    "actor": {
                        "type": "string",
                        "enum": ["manager", "client", "other", "unknown"],
                    },
                    "deadline_text": {"type": "string"},
                    "evidence": {"type": "string"},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
            },
        },
    },
}

# Оценка звонка выполняется отдельным запросом, чтобы не смешивать задачи и чеклист качества.
CALL_EVALUATION_SYSTEM_PROMPT = """
Ты оцениваешь деловой звонок по чеклисту. Не создавай задачи и не пиши свободный отчёт.
Заполни только поля заданной JSON-схемы.

Проверь:
- выявлена ли потребность клиента;
- обсуждался ли бюджет;
- определён ли человек, принимающий решение;
- согласован ли следующий шаг;
- назван ли срок следующего шага.

В missed_key_points добавляй только пропущенные пункты из фиксированного списка.
В risk_signals добавляй только три вида рисков:
- unanswered_objection — возражение осталось без ответа;
- competitor_mentioned — упомянут конкурент;
- client_dissatisfied — клиент явно недоволен.
Для каждого риска приведи точную цитату в evidence.
severity оцени как low, medium или high. Не добавляй иных полей.
""".strip()

CALL_EVALUATION_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["missed_key_points", "risk_signals", "severity"],
    "properties": {
        "missed_key_points": {
            "type": "array",
            "items": {
                "type": "string",
                "enum": [
                    "need_not_identified",
                    "budget_not_discussed",
                    "decision_maker_not_identified",
                    "next_step_not_agreed",
                    "deadline_not_agreed",
                ],
            },
            "uniqueItems": True,
        },
        "risk_signals": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["type", "description", "evidence"],
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": [
                            "unanswered_objection",
                            "competitor_mentioned",
                            "client_dissatisfied",
                        ],
                    },
                    "description": {"type": "string"},
                    "evidence": {"type": "string"},
                },
            },
        },
        "severity": {"type": "string", "enum": ["low", "medium", "high"]},
    },
}
