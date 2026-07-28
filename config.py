from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Локальный .env используется только для разработки и не должен попадать в Git.
load_dotenv()


def required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Environment variable {name} is required")
    return value


@dataclass(frozen=True)
class Settings:
    database_path: Path
    business_timezone: str
    novofon_webhook_token: str
    jobs_token: str
    yandex_api_key: str
    yandex_folder_id: str
    yandex_model_uri: str
    yandex_api_url: str
    bitrix_webhook_url: str
    bitrix_creator_id: int
    bitrix_leader_id: int
    bitrix_extension_map: dict[str, int]
    bitrix_signal_field: str
    confidence_threshold: float
    http_timeout_seconds: int

    @classmethod
    def from_env(cls) -> "Settings":
        # Внутренние номера Novofon сопоставляются с ID сотрудников Bitrix24.
        try:
            raw_map = json.loads(os.getenv("BITRIX_EXTENSION_MAP", "{}"))
        except json.JSONDecodeError as exc:
            raise RuntimeError("BITRIX_EXTENSION_MAP must contain valid JSON") from exc
        if not isinstance(raw_map, dict):
            raise RuntimeError("BITRIX_EXTENSION_MAP must contain a JSON object")
        return cls(
            database_path=Path(os.getenv("DATABASE_PATH", "action_items.db")),
            business_timezone=os.getenv("BUSINESS_TIMEZONE", "Europe/Moscow"),
            novofon_webhook_token=os.getenv("NOVOFON_WEBHOOK_TOKEN", "").strip(),
            jobs_token=os.getenv("JOBS_TOKEN", "").strip(),
            yandex_api_key=required("YANDEX_API_KEY"),
            yandex_folder_id=required("YANDEX_FOLDER_ID"),
            yandex_model_uri=required("YANDEX_MODEL_URI"),
            yandex_api_url=os.getenv(
                "YANDEX_API_URL",
                "https://ai.api.cloud.yandex.net/v1/chat/completions",
            ).rstrip("/"),
            bitrix_webhook_url=required("BITRIX_WEBHOOK_URL").rstrip("/"),
            bitrix_creator_id=int(required("BITRIX_CREATOR_ID")),
            bitrix_leader_id=int(required("BITRIX_LEADER_ID")),
            bitrix_extension_map={str(key): int(value) for key, value in raw_map.items()},
            bitrix_signal_field=os.getenv("BITRIX_SIGNAL_FIELD", "UF_CRM_CALL_SIGNAL"),
            confidence_threshold=float(os.getenv("CONFIDENCE_THRESHOLD", "0.75")),
            http_timeout_seconds=int(os.getenv("HTTP_TIMEOUT_SECONDS", "20")),
        )
