"""Подготовка базы данных SQLite."""

import sqlite3
from contextlib import closing
from pathlib import Path


def prepare_database(path, engine, metadata):
    """Импорт прежней базы и однократное обновление структуры таблиц."""
    source = Path("/previous/expenses.db")
    if source.is_file():
        with closing(sqlite3.connect(path)) as db:
            if db.execute("PRAGMA schema_version").fetchone()[0] == 0:
                with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as old:
                    old.backup(db)

    with engine.begin() as db:
        # Версия 0 соответствует базе до введения нумерации схемы.
        db.exec_driver_sql("BEGIN IMMEDIATE")
        version = db.exec_driver_sql("PRAGMA user_version").scalar()
        if version >= 2:
            return

        table = db.exec_driver_sql("""
            SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'expenses'
        """).first()
        if table:
            migrate_tables(db, metadata)
        else:
            metadata.create_all(db)

        if db.exec_driver_sql("PRAGMA foreign_key_check").first():
            raise ValueError("Нарушена связь расхода с категорией")
        db.exec_driver_sql("PRAGMA user_version = 2")


def migrate_tables(db, metadata):
    """Перенос категорий и расходов в таблицы с новыми ограничениями."""
    db.exec_driver_sql("ALTER TABLE expenses RENAME TO old_expenses")
    db.exec_driver_sql("ALTER TABLE categories RENAME TO old_categories")

    # Имена индексов в SQLite должны быть уникальны в пределах базы.
    db.exec_driver_sql("DROP INDEX IF EXISTS idx_expenses_date")
    db.exec_driver_sql("DROP INDEX IF EXISTS idx_expenses_category_date")

    # Для новой и существующей базы используются одни и те же модели.
    metadata.create_all(db)
    db.exec_driver_sql("""
        INSERT INTO categories (id, name)
        SELECT id, name FROM old_categories
    """)

    # В ранней версии суммы хранились в рублях в столбце amount.
    column = db.exec_driver_sql("""
        SELECT name FROM pragma_table_info('old_expenses') WHERE name = 'amount_kopecks'
    """).first()
    if column:
        db.exec_driver_sql("""
            INSERT INTO expenses (id, amount_kopecks, date, description, category_id)
            SELECT id, amount_kopecks, date, description, category_id FROM old_expenses
        """)
    else:
        db.exec_driver_sql("""
            INSERT INTO expenses (id, amount_kopecks, date, description, category_id)
            SELECT id, CAST(ROUND(amount * 100) AS INTEGER), date, description, category_id
            FROM old_expenses
        """)

    # Сохранение последнего выданного номера даже после удаления записи.
    for table in ("categories", "expenses"):
        old_number = db.exec_driver_sql(
            "SELECT seq FROM sqlite_sequence WHERE name = ?", ("old_" + table,)
        ).scalar()
        if old_number is not None:
            result = db.exec_driver_sql(
                "UPDATE sqlite_sequence SET seq = max(seq, ?) WHERE name = ?",
                (old_number, table),
            )
            if result.rowcount == 0:
                db.exec_driver_sql(
                    "INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)",
                    (table, old_number),
                )

    # Сначала удаляется зависимая таблица расходов.
    db.exec_driver_sql("DROP TABLE old_expenses")
    db.exec_driver_sql("DROP TABLE old_categories")
