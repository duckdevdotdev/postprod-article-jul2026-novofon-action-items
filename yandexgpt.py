from __future__ import annotations

import json
from typing import Any, TypeVar

import requests
from pydantic import BaseModel, ValidationError

from config import Settings
from prompts import (
    ACTION_ITEMS_JSON_SCHEMA,
    ACTION_ITEMS_SYSTEM_PROMPT,
    CALL_EVALUATION_JSON_SCHEMA,
    CALL_EVALUATION_SYSTEM_PROMPT,
)
from schemas import CallEvaluation, ExtractionResult

T = TypeVar("T", bound=BaseModel)


class YandexGPTError(RuntimeError):
    pass


class YandexGPTTruncatedError(YandexGPTError):
    pass


class YandexGPTClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.session = requests.Session()

    def _complete_json(
        self,
        *,
        system_prompt: str,
        user_text: str,
        schema_name: str,
        schema: dict[str, Any],
        response_model: type[T],
    ) -> T:
        # JSON Schema ограничивает ответ модели, затем результат повторно проверяет Pydantic.
        payload = {
            "model": self.settings.yandex_model_uri,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_text},
            ],
            "temperature": 0.1,
            "max_tokens": 2500,
            "stream": False,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "schema": schema,
                },
            },
        }
        headers = {
            "Authorization": f"Api-Key {self.settings.yandex_api_key}",
            "OpenAI-Project": self.settings.yandex_folder_id,
            "Content-Type": "application/json",
        }

        try:
            response = self.session.post(
                self.settings.yandex_api_url,
                json=payload,
                headers=headers,
                timeout=self.settings.http_timeout_seconds,
            )
            response.raise_for_status()
            body = response.json()
            choice = body["choices"][0]
            finish_reason = choice.get("finish_reason")
            # Обрезанный ответ нельзя принимать как полный результат анализа.
            if finish_reason not in {None, "stop"}:
                raise YandexGPTTruncatedError(
                    f"YandexGPT response was not completed: finish_reason={finish_reason}"
                )
            text = choice["message"]["content"]
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
            raise YandexGPTError(f"YandexGPT request failed: {exc}") from exc

        try:
            parsed = json.loads(text)
            return response_model.model_validate(parsed)
        except (json.JSONDecodeError, ValidationError) as exc:
            raise YandexGPTError(f"YandexGPT returned invalid structured data: {exc}") from exc

    def extract_action_items(self, transcript: str) -> ExtractionResult:
        return self._complete_json(
            system_prompt=ACTION_ITEMS_SYSTEM_PROMPT,
            user_text=f"Расшифровка звонка:\n{transcript}",
            schema_name="call_action_items",
            schema=ACTION_ITEMS_JSON_SCHEMA,
            response_model=ExtractionResult,
        )

    def evaluate_call(self, transcript: str) -> CallEvaluation:
        return self._complete_json(
            system_prompt=CALL_EVALUATION_SYSTEM_PROMPT,
            user_text=f"Расшифровка звонка:\n{transcript}",
            schema_name="call_evaluation",
            schema=CALL_EVALUATION_JSON_SCHEMA,
            response_model=CallEvaluation,
        )
