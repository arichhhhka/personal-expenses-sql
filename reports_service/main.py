"""Сервис отчётов по личным расходам."""

from datetime import date
from decimal import Decimal
from typing import List, Optional

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# Адрес основного сервиса в сети Docker Compose
MAIN_SERVICE_URL = "http://main_service:8000"

app = FastAPI(
    title="Сервис отчётов",
    description="Общая сумма расходов и суммы по категориям за период.",
    version="1.0",
)

# Настройка междоменных запросов (CORS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class CategorySum(BaseModel):
    category_id: int
    category_name: str
    total: str


class ReportResponse(BaseModel):
    from_date: Optional[date]
    to_date: Optional[date]
    total_amount: str
    by_category: List[CategorySum]


def rubles(kopecks):
    """Сумма в рублях с двумя знаками после десятичной точки."""
    amount = Decimal(kopecks) / 100
    return f"{amount:.2f}"


@app.get("/report", response_model=ReportResponse)
def get_report(
    from_date: Optional[date] = Query(None, description="Первый день включительно. Формат ГГГГ-ММ-ДД, например 2026-01-01."),
    to_date: Optional[date] = Query(None, description="Последний день включительно. Формат ГГГГ-ММ-ДД, например 2026-12-31."),
    category_id: Optional[int] = Query(None, description="Фильтр по категории"),
):
    """Итоги по категориям и общая сумма в рублях в виде десятичных строк."""

    # Параметры отбора расходов
    if from_date and to_date and from_date > to_date:
        raise HTTPException(400, "Дата начала позже даты окончания")
    params = {}
    if from_date is not None:
        params["from_date"] = from_date.isoformat()
    if to_date is not None:
        params["to_date"] = to_date.isoformat()
    if category_id is not None:
        params["category_id"] = category_id

    # Получение сумм по категориям через HTTP
    try:
        with httpx.Client(timeout=10.0) as client:
            response = client.get(f"{MAIN_SERVICE_URL}/expenses/summary", params=params)
            response.raise_for_status()
            groups = response.json()
    except httpx.RequestError as e:
        raise HTTPException(
            status_code=503,
            detail=f"Не удалось связаться с основным сервисом: {e}"
        )
    except httpx.HTTPStatusError as e:
        raise HTTPException(
            status_code=502,
            detail=f"Основной сервис вернул ошибку: {e.response.status_code}"
        )

    # Расчёт общего итога в целых копейках.
    total_kopecks = 0
    by_category = []
    for group in groups:
        total_kopecks += group["total_kopecks"]
        category = CategorySum(
            category_id=group["category_id"],
            category_name=group["category_name"],
            total=rubles(group["total_kopecks"]),
        )
        by_category.append(category)

    return ReportResponse(
        from_date=from_date,
        to_date=to_date,
        total_amount=rubles(total_kopecks),
        by_category=by_category,
    )


@app.get("/health")
def health():
    """Проверка доступности сервиса отчётов."""
    return {"status": "ok"}
