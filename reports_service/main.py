"""Сервис отчётов по личным расходам."""

from datetime import date
from decimal import Decimal, localcontext
import os
from typing import List, Optional

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, TypeAdapter

# Адрес основного сервиса в сети Docker Compose
MAIN_SERVICE_URL = os.getenv("MAIN_SERVICE_URL", "http://main_service:8000")

MAX_ID = 9223372036854775807


class ErrorResponse(BaseModel):
    detail: str


def error(description):
    return {"model": ErrorResponse, "description": description}


app = FastAPI(
    title="Сервис отчётов",
    description="Общая сумма расходов и суммы по категориям за период.",
    version="1.0",
)

# Настройка междоменных запросов (CORS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("FRONTEND_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080").split(","),
    allow_methods=["GET"],
    allow_headers=["Content-Type"],
)


class CategoryTotal(BaseModel):
    """Структура строки сводки основного сервиса."""
    category_id: int = Field(strict=True, ge=1, le=MAX_ID)
    category_name: str = Field(min_length=1, max_length=50, pattern=r"\S")
    total_kopecks: int = Field(strict=True, gt=0)


summary = TypeAdapter(List[CategoryTotal])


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
    with localcontext() as context:
        context.prec = max(28, len(str(kopecks)))
        amount = Decimal(kopecks) / 100
        return f"{amount:.2f}"


@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    field = error.errors()[0]["loc"][-1]
    message = "Введите дату в формате ГГГГ-ММ-ДД, например 2026-01-01"
    if field == "category_id":
        message = f"Номер категории должен быть от 1 до {MAX_ID}"
    return JSONResponse(status_code=422, content={"detail": message})


@app.get("/report", response_model=ReportResponse, responses={
    400: error("Дата начала позже даты окончания"),
    422: error("Некорректная дата или номер категории"),
    502: error("Ошибка ответа основного сервиса"),
    503: error("Основной сервис недоступен"),
})
def get_report(
    from_date: Optional[date] = Query(None, description="Первый день включительно. Формат ГГГГ-ММ-ДД, например 2026-01-01."),
    to_date: Optional[date] = Query(None, description="Последний день включительно. Формат ГГГГ-ММ-ДД, например 2026-12-31."),
    category_id: Optional[int] = Query(None, ge=1, le=MAX_ID, description="Фильтр по категории"),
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
            groups = summary.validate_python(response.json())
            ids = [group.category_id for group in groups]
            if len(set(ids)) != len(ids) or (category_id is not None and ids and ids != [category_id]):
                raise ValueError("Некорректный список категорий")
    except ValueError:
        raise HTTPException(502, "Основной сервис вернул некорректные данные отчёта")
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
        total_kopecks += group.total_kopecks
        category = CategorySum(
            category_id=group.category_id,
            category_name=group.category_name,
            total=rubles(group.total_kopecks),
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
