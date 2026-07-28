from __future__ import annotations

import logging

from fastapi import FastAPI, Header, HTTPException, Query

from bitrix24 import Bitrix24Client, Bitrix24Error
from config import Settings
from database import Database
from schemas import NovofonTranscriptWebhook
from services import CallProcessor
from yandexgpt import YandexGPTClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

settings = Settings.from_env()
database = Database(settings.database_path)
database.init()
bitrix = Bitrix24Client(settings)
ai = YandexGPTClient(settings)
processor = CallProcessor(settings=settings, database=database, bitrix=bitrix, ai=ai)

app = FastAPI(title="Novofon Action Items", version="1.0.0")


def require_token(actual: str | None, expected: str, name: str) -> None:
    # В продакшене токены должны быть заданы: пустое значение отключает эту проверку.
    if expected and actual != expected:
        raise HTTPException(status_code=401, detail=f"Invalid {name}")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/webhooks/novofon/transcript")
def novofon_transcript(
    payload: NovofonTranscriptWebhook,
    x_webhook_token: str | None = Header(default=None),
) -> dict[str, object]:
    require_token(x_webhook_token, settings.novofon_webhook_token, "webhook token")
    return processor.process_webhook(payload)


# Эндпоинты /jobs/* вызываются cron-планировщиком и защищены X-Jobs-Token.
@app.post("/jobs/retry-crm")
def retry_crm(
    x_jobs_token: str | None = Header(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
) -> dict[str, int]:
    require_token(x_jobs_token, settings.jobs_token, "jobs token")
    return processor.retry_pending_crm(limit=limit)


@app.post("/jobs/end-of-shift-digest")
def end_of_shift_digest(
    x_jobs_token: str | None = Header(default=None),
    date: str | None = Query(default=None, description="YYYY-MM-DD"),
) -> dict[str, object]:
    require_token(x_jobs_token, settings.jobs_token, "jobs token")
    try:
        return processor.send_end_of_shift_digest(date)
    except (ValueError, Bitrix24Error) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
