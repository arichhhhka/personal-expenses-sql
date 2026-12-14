import sqlite3
from pathlib import Path
from contextlib import closing


def prepare_database(path):
    """Импортируем прежнюю базу и обновляем обе старые версии таблицы расходов."""
    source = Path("/previous/expenses.db")
    with closing(sqlite3.connect(path)) as db:
        if source.is_file() and not db.execute("PRAGMA schema_version").fetchone()[0]:
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as old:
                old.backup(db)

        db.execute("PRAGMA foreign_keys = ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            schema = db.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='expenses'"
            ).fetchone()
            if not schema:
                return  # На пустой базе таблицы создаст SQLAlchemy.
            columns = {row[1] for row in db.execute("PRAGMA table_info(expenses)")}
            if "amount_kopecks" in columns and "AUTOINCREMENT" in schema[0].upper():
                return

            db.execute("""CREATE TABLE converted_expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                amount_kopecks INTEGER NOT NULL CHECK (amount_kopecks > 0),
                date DATE NOT NULL, description TEXT,
                category_id INTEGER NOT NULL REFERENCES categories(id)
            )""")
            amount = "amount_kopecks" if "amount_kopecks" in columns else "CAST(ROUND(amount * 100) AS INTEGER)"
            db.execute(f"""INSERT INTO converted_expenses
                SELECT id, {amount}, date, description, category_id
                FROM expenses""")
            db.execute("DROP TABLE expenses")
            db.execute("ALTER TABLE converted_expenses RENAME TO expenses")
            db.execute("CREATE INDEX ix_expenses_id ON expenses(id)")
