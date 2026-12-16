"""Основной сервис учёта личных расходов."""

import datetime
from decimal import Decimal
import os
from pathlib import Path as FilePath
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Path, Query
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    CheckConstraint, Column, Computed, Date, ForeignKey, Index,
    Integer, String, Text, create_engine, event, func,
)
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

from database import prepare_database

MAX_ID = 9223372036854775807

# Подключение к базе данных SQLite
DATA_DIR = FilePath(__file__).resolve().parent / "data"
DATA_DIR.mkdir(exist_ok=True)

DATABASE_URL = f"sqlite:///{(DATA_DIR / 'expenses.db').as_posix()}"

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False}
)

SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

Base = declarative_base()


class CategoryDB(Base):
    """Таблица категорий."""
    __tablename__ = "categories"
    __table_args__ = (
        CheckConstraint("length(trim(name)) BETWEEN 1 AND 50"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True)
    version = Column(Integer, nullable=False, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    name = Column(String(50), nullable=False, unique=True)

    # Отношение «один ко многим» между категориями и расходами.
    expenses = relationship("ExpenseDB", back_populates="category")


class ExpenseDB(Base):
    """Таблица расходов."""
    __tablename__ = "expenses"
    __table_args__ = (
        CheckConstraint("typeof(amount_kopecks) = 'integer' AND amount_kopecks > 0"),
        CheckConstraint("description IS NULL OR length(description) <= 200"),
        Index("idx_expenses_date", "date"),
        Index("idx_expenses_category_date", "category_id", "date"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True)
    version = Column(Integer, nullable=False, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    amount_kopecks = Column(Integer, nullable=False)
    date = Column(Date, nullable=False)
    description = Column(String(200), default="")
    category_id = Column(Integer, ForeignKey("categories.id"), nullable=False)

    # Вычисляемый столбец для отображения суммы в рублях.
    amount_rubles = Column(Text, Computed(
        "printf('%d,%02d ₽', amount_kopecks / 100, amount_kopecks % 100)",
        persisted=False,
    ))

    category = relationship("CategoryDB", back_populates="expenses")


class ExactSum:
    """Суммирование целых копеек при переполнении встроенной функции SUM."""

    def __init__(self):
        self.total = 0

    def step(self, amount):
        self.total += amount

    def finalize(self):
        # Значение за пределами INTEGER возвращается в виде строки.
        return str(self.total)


# Контроль внешних ключей при каждом подключении к SQLite.
@event.listens_for(engine, "connect")
def configure_sqlite(connection, record):
    connection.create_aggregate("exact_sum", 1, ExactSum)
    connection.create_function("casefold", 1, lambda value: (value or "").casefold())
    connection.execute("PRAGMA foreign_keys = ON")


prepare_database(DATA_DIR / "expenses.db", engine, Base.metadata)


class CategoryInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(..., min_length=1, max_length=50)


class CategoryResponse(BaseModel):
    id: int
    version: int
    name: str

    model_config = ConfigDict(from_attributes=True)


class ExpenseCreate(BaseModel):
    amount: Decimal = Field(..., gt=0, max_digits=14, decimal_places=2, description="Сумма должна быть больше 0")
    date: datetime.date
    description: str = Field("", max_length=200)
    category_id: int = Field(ge=1, le=MAX_ID)
    category_version: int = Field(ge=1, le=MAX_ID, description="Версия из GET /categories")


class ExpenseUpdate(BaseModel):
    amount: Optional[Decimal] = Field(None, gt=0, max_digits=14, decimal_places=2)
    date: Optional[datetime.date] = None
    description: Optional[str] = Field(None, max_length=200)
    category_id: Optional[int] = Field(None, ge=1, le=MAX_ID)
    category_version: Optional[int] = Field(
        None, ge=1, le=MAX_ID, description="Обязательна при передаче category_id. Значение из GET /categories."
    )


class CategoryTotal(BaseModel):
    category_id: int
    category_name: str
    total_kopecks: int


class ExpenseResponse(BaseModel):
    id: int
    version: int
    amount: str
    date: datetime.date
    description: str
    category_id: int
    category_name: str = ""


class ErrorResponse(BaseModel):
    detail: str


def error(description):
    return {"model": ErrorResponse, "description": description}


app = FastAPI(
    title="Основной сервис учёта расходов",
    description="Учёт категорий и расходов, расчёт сумм по категориям.",
    version="1.0",
)

# Настройка междоменных запросов (CORS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("FRONTEND_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080").split(","),
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type"],
)


@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    field = error.errors()[0]["loc"][-1]
    messages = {
        "amount": "Введите положительную сумму в рублях, не более двух знаков после запятой и до 12 цифр до запятой",
        "comment": "Поисковый запрос — не более 200 символов",
        "description": "Комментарий — не более 200 символов",
        "name": "Введите название от 1 до 50 символов",
        "date": "Укажите дату расхода",
        "category_id": f"Номер категории должен быть от 1 до {MAX_ID}",
        "expense_id": f"Номер расхода должен быть от 1 до {MAX_ID}",
        "version": "Укажите текущую версию записи",
        "category_version": "Укажите версию категории из GET /categories",
        "limit": "Размер страницы должен быть от 1 до 100",
        "offset": f"Смещение должно быть от 0 до {MAX_ID}",
        "from_date": "Введите дату начала в формате ГГГГ-ММ-ДД, например 2026-01-01",
        "to_date": "Введите дату окончания в формате ГГГГ-ММ-ДД, например 2026-12-31",
    }
    return JSONResponse(status_code=422, content={"detail": messages.get(field, "Проверьте параметры запроса")})


CONFLICT = "Запись уже изменена. Обновите страницу и повторите действие."
VERSION = Query(..., ge=1, le=MAX_ID, description="Версия записи из ответа GET")


def check_version(record, version):
    if record.version != version:
        raise HTTPException(409, CONFLICT)


# Контроль версии при одновременном выполнении запросов средствами SQLAlchemy.
@app.exception_handler(StaleDataError)
async def version_conflict(request, error):
    return JSONResponse(status_code=409, content={"detail": CONFLICT})


# Операции с категориями

def save_category(db):
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(400, "Категория с таким именем уже существует")


@app.get("/categories", response_model=List[CategoryResponse])
def get_categories():
    """Список категорий."""
    with SessionLocal() as db:
        return db.query(CategoryDB).order_by(CategoryDB.id).all()


@app.post("/categories", response_model=CategoryResponse, status_code=201, responses={
    400: error("Категория с таким именем уже существует"),
    422: error("Некорректные параметры запроса"),
})
def create_category(category: CategoryInput):
    """Создание категории."""
    with SessionLocal() as db:
        new_cat = CategoryDB(name=category.name)
        db.add(new_cat)
        save_category(db)
        db.refresh(new_cat)
        return new_cat


@app.put("/categories/{category_id}", response_model=CategoryResponse, responses={
    400: error("Категория с таким именем уже существует"),
    404: error("Запись не найдена"),
    409: error("Версия записи устарела"),
    422: error("Некорректные параметры запроса"),
})
def update_category(
    category: CategoryInput,
    category_id: int = Path(..., ge=1, le=MAX_ID),
    version: int = VERSION,
):
    """Изменение названия категории."""
    with SessionLocal() as db:
        cat = db.get(CategoryDB, category_id)

        if not cat:
            raise HTTPException(status_code=404, detail="Категория не найдена")
        check_version(cat, version)

        cat.name = category.name
        save_category(db)
        db.refresh(cat)
        return cat


@app.delete("/categories/{category_id}", responses={
    400: error("У категории есть расходы"),
    404: error("Запись не найдена"),
    409: error("Версия записи устарела"),
    422: error("Некорректные параметры запроса"),
})
def delete_category(
    category_id: int = Path(..., ge=1, le=MAX_ID),
    version: int = VERSION,
):
    """Удаление категории без расходов."""
    with SessionLocal() as db:
        cat = db.get(CategoryDB, category_id)

        if not cat:
            raise HTTPException(status_code=404, detail="Категория не найдена")
        check_version(cat, version)

        # Запрет удаления категории с расходами.
        has_expenses = db.query(ExpenseDB).filter(ExpenseDB.category_id == category_id).first()
        if has_expenses:
            raise HTTPException(
                status_code=400,
                detail="Нельзя удалить категорию, у которой есть расходы"
            )

        db.delete(cat)
        db.commit()
        return {"detail": "Категория удалена"}


# Операции с расходами

def rubles(kopecks):
    """Сумма в рублях с двумя знаками после десятичной точки."""
    amount = Decimal(kopecks) / 100
    return f"{amount:.2f}"


def expense_response(expense, category_name):
    """Данные расхода для отображения в приложении."""
    return ExpenseResponse(
        id=expense.id,
        version=expense.version,
        amount=rubles(expense.amount_kopecks),
        date=expense.date,
        description=expense.description or "",
        category_id=expense.category_id,
        category_name=category_name,
    )


def filter_expenses(query, from_date, to_date, category_id):
    """Общие условия отбора расходов для истории и отчёта."""
    if from_date and to_date and from_date > to_date:
        raise HTTPException(400, "Дата начала позже даты окончания")

    if from_date is not None:
        query = query.filter(ExpenseDB.date >= from_date)

    if to_date is not None:
        query = query.filter(ExpenseDB.date <= to_date)

    if category_id is not None:
        query = query.filter(ExpenseDB.category_id == category_id)
    return query


@app.get("/expenses/summary", response_model=List[CategoryTotal], responses={
    400: error("Дата начала позже даты окончания"),
    422: error("Некорректные параметры запроса"),
})
def get_expense_summary(
    from_date: Optional[datetime.date] = Query(None, description="Первый день включительно. Формат ГГГГ-ММ-ДД, например 2026-01-01."),
    to_date: Optional[datetime.date] = Query(None, description="Последний день включительно. Формат ГГГГ-ММ-ДД, например 2026-12-31."),
    category_id: Optional[int] = Query(None, ge=1, le=MAX_ID, description="Фильтр по категории"),
):
    """Итоги по категориям за период в целых копейках для сервиса отчётов."""
    with SessionLocal() as db:
        total = func.sum(ExpenseDB.amount_kopecks).label("total_kopecks")
        query = db.query(
            ExpenseDB.category_id,
            CategoryDB.name.label("category_name"),
            total,
        ).join(CategoryDB, ExpenseDB.category_id == CategoryDB.id)
        query = filter_expenses(query, from_date, to_date, category_id)
        query = query.group_by(ExpenseDB.category_id, CategoryDB.name)
        try:
            return query.order_by(total.desc(), ExpenseDB.category_id).all()
        except OperationalError as exc:
            if "integer overflow" not in str(exc.orig):
                raise
            # Повторная группировка с точным суммированием больших значений.
            rows = query.with_entities(
                ExpenseDB.category_id, CategoryDB.name, func.exact_sum(ExpenseDB.amount_kopecks)
            ).all()
            groups = [
                CategoryTotal(category_id=key, category_name=name, total_kopecks=int(value))
                for key, name, value in rows
            ]
            return sorted(groups, key=lambda item: (-item.total_kopecks, item.category_id))


@app.get("/expenses", response_model=List[ExpenseResponse], responses={
    400: error("Дата начала позже даты окончания"),
    422: error("Некорректные параметры запроса"),
})
def get_expenses(
    from_date: Optional[datetime.date] = Query(None, description="Первый день включительно. Формат ГГГГ-ММ-ДД, например 2026-01-01."),
    to_date: Optional[datetime.date] = Query(None, description="Последний день включительно. Формат ГГГГ-ММ-ДД, например 2026-12-31."),
    category_id: Optional[int] = Query(None, ge=1, le=MAX_ID, description="Фильтр по категории"),
    comment: Optional[str] = Query(None, max_length=200, description="Часть комментария без учёта регистра"),
    amount: Optional[Decimal] = Query(None, gt=0, max_digits=14, decimal_places=2, description="Точная сумма в рублях"),
    limit: int = Query(20, ge=1, le=100, description="Количество записей на странице"),
    offset: int = Query(0, ge=0, le=MAX_ID, description="Количество пропущенных записей"),
):
    """История расходов за период с фильтром по категории."""
    with SessionLocal() as db:
        query = db.query(ExpenseDB, CategoryDB.name).join(
            CategoryDB, ExpenseDB.category_id == CategoryDB.id
        )
        query = filter_expenses(query, from_date, to_date, category_id)
        if comment and comment.strip():
            query = query.filter(func.instr(func.casefold(ExpenseDB.description), comment.strip().casefold()) > 0)
        if amount is not None:
            query = query.filter(ExpenseDB.amount_kopecks == int(amount * 100))
        query = query.order_by(ExpenseDB.date.desc(), ExpenseDB.id.desc())
        expenses = query.offset(offset).limit(limit).all()

        result = []
        for expense, category_name in expenses:
            result.append(expense_response(expense, category_name))
        return result


@app.post("/expenses", response_model=ExpenseResponse, status_code=201, responses={
    400: error("Категория не найдена"),
    409: error("Версия записи устарела"),
    422: error("Некорректные параметры запроса"),
})
def create_expense(expense: ExpenseCreate):
    """Добавление расхода."""
    with SessionLocal() as db:
        # Запрет параллельной записи между проверкой версии и сохранением.
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        cat = db.get(CategoryDB, expense.category_id)
        if not cat:
            raise HTTPException(status_code=400, detail="Категория не найдена")

        check_version(cat, expense.category_version)
        new_exp = ExpenseDB(
            amount_kopecks=int(expense.amount * 100),
            date=expense.date,
            description=expense.description or "",
            category_id=expense.category_id,
        )
        db.add(new_exp)
        db.commit()
        db.refresh(new_exp)

        return expense_response(new_exp, cat.name)


@app.put("/expenses/{expense_id}", response_model=ExpenseResponse, responses={
    400: error("Категория не найдена"),
    404: error("Запись не найдена"),
    409: error("Версия записи устарела"),
    422: error("Некорректные параметры запроса"),
})
def update_expense(
    expense: ExpenseUpdate,
    expense_id: int = Path(..., ge=1, le=MAX_ID),
    version: int = VERSION,
):
    """Изменение указанных полей расхода."""
    with SessionLocal() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        exp = db.get(ExpenseDB, expense_id)

        if not exp:
            raise HTTPException(status_code=404, detail="Расход не найден")
        check_version(exp, version)

        if expense.amount is not None:
            exp.amount_kopecks = int(expense.amount * 100)
        if expense.date is not None:
            exp.date = expense.date
        if expense.description is not None:
            exp.description = expense.description
        if (expense.category_id is None) != (expense.category_version is None):
            raise HTTPException(422, "Номер и версия категории передаются вместе")
        if expense.category_id is not None:
            cat = db.get(CategoryDB, expense.category_id)
            if not cat:
                raise HTTPException(status_code=400, detail="Категория не найдена")
            check_version(cat, expense.category_version)
            exp.category_id = expense.category_id

        db.commit()
        db.refresh(exp)

        return expense_response(exp, exp.category.name)


@app.delete("/expenses/{expense_id}", responses={
    404: error("Запись не найдена"),
    409: error("Версия записи устарела"),
    422: error("Некорректные параметры запроса"),
})
def delete_expense(
    expense_id: int = Path(..., ge=1, le=MAX_ID),
    version: int = VERSION,
):
    """Удаление расхода."""
    with SessionLocal() as db:
        exp = db.get(ExpenseDB, expense_id)

        if not exp:
            raise HTTPException(status_code=404, detail="Расход не найден")
        check_version(exp, version)

        db.delete(exp)
        db.commit()
        return {"detail": "Расход удалён"}
