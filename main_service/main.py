"""Основной сервис учёта личных расходов."""

import datetime
from decimal import Decimal
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    CheckConstraint, Column, Computed, Date, ForeignKey, Index,
    Integer, String, Text, create_engine, event, func,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

from database import prepare_database

# Подключение к базе данных SQLite
DATA_DIR = Path(__file__).resolve().parent / "data"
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
    name = Column(String(50), nullable=False, unique=True)

    # Отношение «один ко многим» между категориями и расходами.
    expenses = relationship("ExpenseDB", back_populates="category")


class ExpenseDB(Base):
    """Таблица расходов."""
    __tablename__ = "expenses"
    __table_args__ = (
        CheckConstraint("amount_kopecks > 0"),
        CheckConstraint("description IS NULL OR length(description) <= 200"),
        Index("idx_expenses_date", "date"),
        Index("idx_expenses_category_date", "category_id", "date"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True)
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


# Контроль внешних ключей при каждом подключении к SQLite.
@event.listens_for(engine, "connect")
def enable_foreign_keys(connection, record):
    connection.execute("PRAGMA foreign_keys = ON")


prepare_database(DATA_DIR / "expenses.db", engine, Base.metadata)


class CategoryInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(..., min_length=1, max_length=50)


class CategoryResponse(BaseModel):
    id: int
    name: str

    model_config = ConfigDict(from_attributes=True)


class ExpenseCreate(BaseModel):
    amount: Decimal = Field(..., gt=0, max_digits=14, decimal_places=2, description="Сумма должна быть больше 0")
    date: datetime.date
    description: str = Field("", max_length=200)
    category_id: int


class ExpenseUpdate(BaseModel):
    amount: Optional[Decimal] = Field(None, gt=0, max_digits=14, decimal_places=2)
    date: Optional[datetime.date] = None
    description: Optional[str] = Field(None, max_length=200)
    category_id: Optional[int] = None


class CategoryTotal(BaseModel):
    category_id: int
    category_name: str
    total_kopecks: int


class ExpenseResponse(BaseModel):
    id: int
    amount: str
    date: datetime.date
    description: str
    category_id: int
    category_name: str = ""


app = FastAPI(
    title="Основной сервис учёта расходов",
    description="Учёт категорий и расходов, расчёт сумм по категориям.",
    version="1.0",
)

# Настройка междоменных запросов (CORS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    field = error.errors()[0]["loc"][-1]
    messages = {
        "amount": "Введите положительную сумму в рублях, не более двух знаков после запятой и до 12 цифр до запятой",
        "description": "Комментарий — не более 200 символов",
        "name": "Введите название от 1 до 50 символов",
        "date": "Укажите дату расхода",
        "category_id": "Укажите номер категории",
        "from_date": "Введите дату начала в формате ГГГГ-ММ-ДД, например 2026-01-01",
        "to_date": "Введите дату окончания в формате ГГГГ-ММ-ДД, например 2026-12-31",
    }
    return JSONResponse(status_code=422, content={"detail": messages.get(field, "Проверьте параметры запроса")})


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


@app.post("/categories", response_model=CategoryResponse, status_code=201)
def create_category(category: CategoryInput):
    """Создание категории."""
    with SessionLocal() as db:
        new_cat = CategoryDB(name=category.name)
        db.add(new_cat)
        save_category(db)
        db.refresh(new_cat)
        return new_cat


@app.put("/categories/{category_id}", response_model=CategoryResponse)
def update_category(category_id: int, category: CategoryInput):
    """Изменение названия категории."""
    with SessionLocal() as db:
        cat = db.get(CategoryDB, category_id)

        if not cat:
            raise HTTPException(status_code=404, detail="Категория не найдена")

        cat.name = category.name
        save_category(db)
        db.refresh(cat)
        return cat


@app.delete("/categories/{category_id}")
def delete_category(category_id: int):
    """Удаление категории без расходов."""
    with SessionLocal() as db:
        cat = db.get(CategoryDB, category_id)

        if not cat:
            raise HTTPException(status_code=404, detail="Категория не найдена")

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


@app.get("/expenses/summary", response_model=List[CategoryTotal])
def get_expense_summary(
    from_date: Optional[datetime.date] = Query(None, description="Первый день включительно. Формат ГГГГ-ММ-ДД, например 2026-01-01."),
    to_date: Optional[datetime.date] = Query(None, description="Последний день включительно. Формат ГГГГ-ММ-ДД, например 2026-12-31."),
    category_id: Optional[int] = Query(None, description="Фильтр по категории"),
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
        return query.order_by(total.desc(), ExpenseDB.category_id).all()


@app.get("/expenses", response_model=List[ExpenseResponse])
def get_expenses(
    from_date: Optional[datetime.date] = Query(None, description="Первый день включительно. Формат ГГГГ-ММ-ДД, например 2026-01-01."),
    to_date: Optional[datetime.date] = Query(None, description="Последний день включительно. Формат ГГГГ-ММ-ДД, например 2026-12-31."),
    category_id: Optional[int] = Query(None, description="Фильтр по категории"),
):
    """История расходов за период с фильтром по категории."""
    with SessionLocal() as db:
        query = db.query(ExpenseDB, CategoryDB.name).join(
            CategoryDB, ExpenseDB.category_id == CategoryDB.id
        )
        query = filter_expenses(query, from_date, to_date, category_id)
        expenses = query.order_by(ExpenseDB.date.desc()).all()

        result = []
        for expense, category_name in expenses:
            result.append(expense_response(expense, category_name))
        return result


@app.post("/expenses", response_model=ExpenseResponse, status_code=201)
def create_expense(expense: ExpenseCreate):
    """Добавление расхода."""
    with SessionLocal() as db:
        cat = db.get(CategoryDB, expense.category_id)
        if not cat:
            raise HTTPException(status_code=400, detail="Категория не найдена")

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


@app.put("/expenses/{expense_id}", response_model=ExpenseResponse)
def update_expense(expense_id: int, expense: ExpenseUpdate):
    """Изменение указанных полей расхода."""
    with SessionLocal() as db:
        exp = db.get(ExpenseDB, expense_id)

        if not exp:
            raise HTTPException(status_code=404, detail="Расход не найден")

        if expense.amount is not None:
            exp.amount_kopecks = int(expense.amount * 100)
        if expense.date is not None:
            exp.date = expense.date
        if expense.description is not None:
            exp.description = expense.description
        if expense.category_id is not None:
            cat = db.get(CategoryDB, expense.category_id)
            if not cat:
                raise HTTPException(status_code=400, detail="Категория не найдена")
            exp.category_id = expense.category_id

        db.commit()
        db.refresh(exp)

        return expense_response(exp, exp.category.name)


@app.delete("/expenses/{expense_id}")
def delete_expense(expense_id: int):
    """Удаление расхода."""
    with SessionLocal() as db:
        exp = db.get(ExpenseDB, expense_id)

        if not exp:
            raise HTTPException(status_code=404, detail="Расход не найден")

        db.delete(exp)
        db.commit()
        return {"detail": "Расход удалён"}
