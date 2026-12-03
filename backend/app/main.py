"""Ilfa Autonomous Dental Analytics & Care Platform — FastAPI entrypoint."""
from contextlib import asynccontextmanager
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .db import connect, ensure_import_schema
from .routers import assistant, dashboard, demo, etl, messages, patients, roi

@asynccontextmanager
async def lifespan(_app: FastAPI):
    with connect() as db, db.cursor() as cur:
        ensure_import_schema(cur)
    yield


swagger_enabled = os.getenv("SWAGGER_ENABLED", "true").strip().lower() == "true"
app = FastAPI(
    lifespan=lifespan,
    docs_url="/docs" if swagger_enabled else None,
    redoc_url="/redoc" if swagger_enabled else None,
    openapi_url="/openapi.json" if swagger_enabled else None,
    title="Ильфа · Автономная платформа аналитики и заботы о пациентах",
    version="2.0.0",
    description="Локальный 152-ФЗ контур: Medallion ETL, SQL/Python аналитика (7 триггеров), CatBoost Hurdle + SHAP, LLM модерация и ROI.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:3000",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(dashboard.router)
app.include_router(patients.router)
app.include_router(patients.queue_router)
app.include_router(messages.router)
app.include_router(demo.router)
app.include_router(etl.router)
app.include_router(roi.router)
app.include_router(assistant.router)


@app.get("/api/health", tags=["system"])
def health():
    return {"status": "ok", "service": "ilfa-backend", "version": "2.0.0"}

from .routers import omnichannel, telegram_links
app.include_router(omnichannel.router)
app.include_router(omnichannel.public)
app.include_router(telegram_links.router)
