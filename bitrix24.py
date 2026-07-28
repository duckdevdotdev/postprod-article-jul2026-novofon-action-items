from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

import requests

from config import Settings


class Bitrix24Error(RuntimeError):
    pass


class MultipleContactsFound(Bitrix24Error):
    pass


class Bitrix24Client:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.session = requests.Session()

    def call(self, method: str, params: dict[str, Any]) -> Any:
        # Все сетевые и API-ошибки приводим к одному типу для общей обработки выше.
        try:
            response = self.session.post(
                f"{self.settings.bitrix_webhook_url}/{method}",
                json=params,
                timeout=self.settings.http_timeout_seconds,
            )
            response.raise_for_status()
            body = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise Bitrix24Error(f"Bitrix24 request {method} failed: {exc}") from exc
        if body.get("error"):
            description = body.get("error_description") or body["error"]
            raise Bitrix24Error(f"Bitrix24 {method}: {description}")
        return body.get("result")

    def find_contact_by_phone(self, phone: str) -> int | None:
        result = self.call(
            "crm.duplicate.findbycomm",
            {"entity_type": "CONTACT", "type": "PHONE", "values": [phone]},
        )
        contact_ids = (result or {}).get("CONTACT") or []
        # При нескольких совпадениях нельзя молча выбирать первый контакт.
        if len(contact_ids) > 1:
            raise MultipleContactsFound(f"Multiple contacts found for phone {phone}")
        return int(contact_ids[0]) if contact_ids else None

    def find_active_deals(self, contact_id: int) -> list[dict[str, Any]]:
        result = self.call(
            "crm.deal.list",
            {
                "select": ["ID", "TITLE", "ASSIGNED_BY_ID", "DATE_MODIFY"],
                "filter": {"CONTACT_ID": contact_id, "CLOSED": "N"},
                "order": {"DATE_MODIFY": "DESC"},
            },
        )
        return [
            {
                "id": item["ID"],
                "title": item.get("TITLE"),
                "assignedById": item.get("ASSIGNED_BY_ID"),
                "updatedTime": item.get("DATE_MODIFY"),
            }
            for item in (result or [])
        ]

    def create_task(
        self,
        *,
        title: str,
        description: str,
        responsible_id: int,
        deal_id: int | None = None,
        deadline: datetime | None = None,
    ) -> str:
        fields: dict[str, Any] = {
            "TITLE": title,
            "DESCRIPTION": description,
            "CREATED_BY": self.settings.bitrix_creator_id,
            "RESPONSIBLE_ID": responsible_id,
        }
        if deal_id is not None:
            fields["UF_CRM_TASK"] = [f"D_{deal_id}"]
        if deadline is not None:
            fields["DEADLINE"] = deadline.isoformat()
        result = self.call("tasks.task.add", {"fields": fields})
        task_id = ((result or {}).get("task") or {}).get("id")
        if task_id is None:
            raise Bitrix24Error("Bitrix24 did not return task id")
        return str(task_id)

    def add_timeline_comment(self, deal_id: int, comment: str) -> str:
        result = self.call(
            "crm.timeline.comment.add",
            {"fields": {"ENTITY_ID": deal_id, "ENTITY_TYPE": "deal", "COMMENT": comment}},
        )
        if result is None:
            raise Bitrix24Error("Bitrix24 did not return timeline comment id")
        return str(result)

    def mark_deal_signal(self, deal_id: int, severity: str) -> None:
        field = self.settings.bitrix_signal_field
        self.call(
            "crm.item.update",
            {
                "entityTypeId": 2,
                "id": deal_id,
                "fields": {field: severity},
                "useOriginalUfNames": "Y" if field.startswith("UF_") else "N",
            },
        )

    def deal_url(self, deal_id: int) -> str:
        # URL портала берём из вебхука, не храним отдельную настройку домена.
        parsed = urlsplit(self.settings.bitrix_webhook_url)
        return f"{parsed.scheme}://{parsed.netloc}/crm/deal/details/{deal_id}/"
