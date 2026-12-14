# Сервис отчётов
# Порт: 8001
# Сам базу не трогает — берёт итоги по категориям из основного сервиса по HTTP

from typing import Optional, List
from datetime import date
from decimal import Decimal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import httpx

# Адрес основного сервиса внутри Docker-сети
# (имя сервиса из docker-compose.yml)
MAIN_SERVICE_URL = "http://main_service:8000"

app = FastAPI(
    title="Сервис отчётов",
    description="Считает общую сумму и суммы по категориям за период",
    version="1.0",
)

# Разрешаем запросы с фронтенда
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------- Модели ответа ----------

class CategorySum(BaseModel):
    category_id: int
    category_name: str
    total: Decimal


class ReportResponse(BaseModel):
    from_date: Optional[date]
    to_date: Optional[date]
    total_amount: Decimal
    by_category: List[CategorySum]


# ЭНДПОИНТ ОТЧЁТА

@app.get("/report", response_model=ReportResponse)
def get_report(
    from_date: Optional[date] = Query(None, description="Первый день включительно. Формат ГГГГ-ММ-ДД, например 2026-01-01."),
    to_date: Optional[date] = Query(None, description="Последний день включительно. Формат ГГГГ-ММ-ДД, например 2026-12-31."),
    category_id: Optional[int] = Query(None, description="Только одна категория"),
):
    """Запрашивает суммы по категориям. Итоги в рублях передаются десятичными строками."""

    # Собираем параметры запроса к основному сервису
    if from_date and to_date and from_date > to_date:
        raise HTTPException(400, "Дата начала позже даты окончания")
    params = {}
    if from_date is not None:
        params["from_date"] = from_date.isoformat()
    if to_date is not None:
        params["to_date"] = to_date.isoformat()
    if category_id is not None:
        params["category_id"] = category_id

    # Делаем HTTP-запрос к основному сервису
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

    # Складываем только итоги групп, без промежуточного преобразования во float.
    total_kopecks = sum(group["total_kopecks"] for group in groups)
    groups.sort(key=lambda group: (-group["total_kopecks"], group["category_id"]))
    by_category = [
        CategorySum(
            category_id=group["category_id"],
            category_name=group["category_name"],
            total=Decimal(group["total_kopecks"]).scaleb(-2),
        )
        for group in groups
    ]

    return ReportResponse(
        from_date=from_date,
        to_date=to_date,
        total_amount=Decimal(total_kopecks).scaleb(-2),
        by_category=by_category,
    )


@app.get("/health")
def health():
    """Простая проверка, что сервис жив"""
    return {"status": "ok"}
