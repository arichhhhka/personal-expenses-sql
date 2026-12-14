"""Подготовка базы данных SQLite."""

import sqlite3
from contextlib import closing
from pathlib import Path


def prepare_database(path):
    """Импорт прежней базы и обновление структуры таблицы расходов."""
    source = Path("/previous/expenses.db")
    with closing(sqlite3.connect(path)) as db:
        # Копирование прежней базы только в пустой том.
        version = db.execute("PRAGMA schema_version").fetchone()[0]
        if source.is_file() and version == 0:
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as old:
                old.backup(db)

        db.execute("PRAGMA foreign_keys = ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            update_expenses(db)


def update_expenses(db):
    """Перенос расходов с сохранением идентификаторов и сумм."""
    table = db.execute("""
        SELECT sql FROM sqlite_master
        WHERE type = 'table' AND name = 'expenses'
    """).fetchone()

    # При первом запуске таблицы создаются средствами SQLAlchemy.
    if table is None:
        return

    schema = table[0].upper()
    if "AMOUNT_KOPECKS" in schema and "AUTOINCREMENT" in schema:
        return

    db.execute("""
        CREATE TABLE converted_expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            amount_kopecks INTEGER NOT NULL CHECK (amount_kopecks > 0),
            date DATE NOT NULL,
            description TEXT,
            category_id INTEGER NOT NULL REFERENCES categories(id)
        )
    """)

    # В ранней версии суммы хранились в рублях в столбце amount.
    if "AMOUNT_KOPECKS" in schema:
        db.execute("""
            INSERT INTO converted_expenses
            SELECT id, amount_kopecks, date, description, category_id FROM expenses
        """)
    else:
        db.execute("""
            INSERT INTO converted_expenses
            SELECT id, CAST(ROUND(amount * 100) AS INTEGER), date, description, category_id
            FROM expenses
        """)

    db.execute("DROP TABLE expenses")
    db.execute("ALTER TABLE converted_expenses RENAME TO expenses")
    db.execute("CREATE INDEX ix_expenses_id ON expenses(id)")
