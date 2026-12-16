"""Проверка сервисов на временной копии проекта."""

import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[1]
temp = tempfile.TemporaryDirectory()
folder = Path(temp.name)
for name in ("main", "database"):
    shutil.copy(ROOT / "main_service" / (name + ".py"), folder)
sys.path.insert(0, str(folder))
sys.path.insert(1, str(ROOT))

import main
from reports_service import main as reports


def tearDownModule():
    main.engine.dispose()
    temp.cleanup()


class ExpensesTest(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(main.engine.url.database), folder / "data" / "expenses.db")
        main.Base.metadata.drop_all(main.engine)
        main.Base.metadata.create_all(main.engine)
        self.api = TestClient(main.app)
        self.reports = TestClient(reports.app)
        self.category = self.api.post("/categories", json={"name": "Еда"}).json()
        self.data = dict(amount="100.01", date="2026-11-01", category_id=1, category_version=1)

    def add(self, **fields):
        response = self.api.post("/expenses", json={**self.data, **fields})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_edit_and_delete(self):
        record = self.add()
        self.assertEqual(record["amount"], "100.01")
        url = "/expenses/1?version=1"
        updated = self.api.put(url, json={"amount": "1500"}).json()
        self.assertEqual(updated.get("version"), 2, updated)
        self.assertEqual(self.api.put(url, json=self.data).status_code, 409)
        self.assertEqual(self.api.delete(url).status_code, 409)
        self.assertEqual(self.api.delete("/expenses/1").status_code, 422)
        self.assertEqual(self.api.get("/expenses").json()[0]["amount"], "1500.00")
        self.assertEqual(self.api.delete("/expenses/1?version=2").status_code, 200)
        self.assertEqual(self.api.get("/expenses").json(), [])
        self.assertEqual(self.add()["id"], 2)
        self.assertEqual(self.api.delete(url).status_code, 404)

    def test_category_version(self):
        url = "/categories/1?version=1"
        self.assertEqual(self.api.put(url, json={"name": "Обед"}).status_code, 200)
        self.assertEqual(self.api.delete(url).status_code, 409)
        self.assertEqual(self.api.post("/expenses", json=self.data).status_code, 409)
        self.assertEqual(self.api.delete("/categories/1?version=2").status_code, 200)
        new = self.api.post("/categories", json={"name": "Дом"}).json()
        self.assertEqual(new["id"], 2)
        self.assertEqual(self.api.delete(url).status_code, 404)

    def test_filters_and_pages(self):
        self.api.post("/categories", json={"name": "Дом"})
        self.add(category_id=2)
        self.add(date="2026-10-30")
        for i in range(21):
            self.add()
        url = "/expenses?category_id=1&from_date=2026-11-01&to_date=2026-11-01"
        page = self.api.get(url).json()
        self.assertEqual([row["id"] for row in page], list(range(23, 3, -1)))
        self.assertEqual(self.api.get(url + "&offset=20&limit=1").json()[0]["id"], 3)

    def test_report(self):
        for i in range(91):
            self.add(amount="999999999999.99")
        self.add(date="2026-10-01")
        self.api.post("/categories", json={"name": "Дом"})
        self.add(category_id=2, amount="0.03")
        params = {"from_date": "2026-11-01"}
        groups = self.api.get("/expenses/summary", params=params)
        self.assertEqual(len(groups.json()), 2)
        self.assertEqual(groups.json()[0]["total_kopecks"], 9099999999999909)
        with patch.object(reports.httpx, "Client") as client:
            get = client.return_value.__enter__.return_value.get
            get.return_value = groups
            result = self.reports.get("/report", params=params).json()
            get.assert_called_once_with(reports.MAIN_SERVICE_URL + "/expenses/summary", params=params)
        self.assertEqual(result["total_amount"], "90999999999999.12")
        self.assertEqual(result["by_category"][0]["total"], "90999999999999.09")

    def test_validation(self):
        for value in ("0", "-1", "100000000000000000000"):
            for api, path in [(self.api, "/expenses"), (self.api, "/expenses/summary"),
                              (self.reports, "/report")]:
                result = api.get(path, params={"category_id": value})
                self.assertEqual(result.status_code, 422)
                self.assertIsInstance(result.json()["detail"], str)
            self.assertEqual(self.api.delete("/expenses/" + value + "?version=1").status_code, 422)
        for amount in ("0", "1.001", "-1"):
            self.assertEqual(self.api.post("/expenses", json=dict(self.data, amount=amount)).status_code, 422)
        with main.engine.begin() as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.connection.execute(
                    "INSERT INTO expenses(amount_kopecks, date, category_id) VALUES(1.5, '2026-11-01', 1)"
                )

    def test_documentation_and_cors(self):
        for api in (self.api, self.reports):
            schema = api.get("/openapi.json").json()
            detail = schema["components"]["schemas"]["ErrorResponse"]["properties"]["detail"]
            self.assertEqual(detail["type"], "string")
            for path, methods in schema["paths"].items():
                for method in methods.values():
                    if "422" in method["responses"]:
                        content = method["responses"]["422"]["content"]
                        self.assertTrue(content["application/json"]["schema"]["$ref"].endswith("/ErrorResponse"))
            for origin in ("http://localhost:8080", "https://example.org"):
                headers = {"Origin": origin, "Access-Control-Request-Method": "GET"}
                response = api.options("/", headers=headers)
                self.assertEqual(response.status_code, 200 if origin.startswith("http:") else 400)

    def test_category_change_during_edit(self):
        self.add()
        self.api.put("/categories/1?version=1", json={"name": "Такси"})
        url = "/expenses/1?version=1"
        self.assertEqual(self.api.put(url, json={"category_id": 1}).status_code, 422)
        self.assertEqual(self.api.put(url, json=self.data).status_code, 409)
        result = self.api.put(url, json=dict(self.data, category_version=2))
        self.assertEqual(result.json()["category_name"], "Такси")

    def test_history_search(self):
        self.add(description="Оплата МЕТРО 5%")
        self.add(description="Метро", amount="12")
        self.add(description="Книги")
        rows = self.api.get("/expenses", params={"comment": "метр", "amount": "100.01"}).json()
        self.assertEqual([row["id"] for row in rows], [1])
        self.assertEqual(len(self.api.get("/expenses", params={"comment": "%"}).json()), 1)
        self.assertEqual(self.api.get("/expenses?amount=0.001").status_code, 422)

    def test_invalid_summary(self):
        import httpx
        with patch.object(reports.httpx, "Client") as client:
            get = client.return_value.__enter__.return_value.get
            for body in (b"?", b"{}", b"[{}]", b'[{"category_id":1,"category_name":"A","total_kopecks":"10"}]'):
                get.return_value = httpx.Response(200, content=body, request=httpx.Request("GET", "http://test"))
                self.assertEqual(self.reports.get("/report").status_code, 502)

    def test_large_summary(self):
        with main.engine.begin() as db:
            db.exec_driver_sql("""
                WITH RECURSIVE numbers(n) AS (
                    SELECT 1 UNION ALL SELECT n + 1 FROM numbers WHERE n < 92234
                )
                INSERT INTO expenses(amount_kopecks, date, category_id)
                SELECT 99999999999999, '2026-11-01', 1 FROM numbers
            """)
        groups = self.api.get("/expenses/summary?category_id=1")
        self.assertEqual(groups.json()[0]["total_kopecks"], 92234 * 99999999999999)
        with patch.object(reports.httpx, "Client") as client:
            client.return_value.__enter__.return_value.get.return_value = groups
            report = self.reports.get("/report?category_id=1").json()
            self.assertEqual(report["total_amount"], "92233999999999077.66")

    def test_migration(self):
        for version in (0, 1):
            engine = create_engine("sqlite://")
            with engine.begin() as db:
                db.exec_driver_sql("CREATE TABLE categories(id INTEGER PRIMARY KEY, name TEXT)")
                db.exec_driver_sql("INSERT INTO categories VALUES(1, 'Еда'), (2, 'Дом')")
                db.exec_driver_sql("DELETE FROM categories WHERE id=2")
                if version == 0:
                    db.exec_driver_sql("CREATE TABLE expenses(id INTEGER PRIMARY KEY, amount REAL, date, description, category_id)")
                    db.exec_driver_sql("INSERT INTO expenses VALUES(1, 12.34, '2026-01-01', '', 1)")
                else:
                    db.exec_driver_sql("CREATE TABLE expenses(id INTEGER PRIMARY KEY AUTOINCREMENT, amount_kopecks INTEGER, date, description, category_id)")
                    db.exec_driver_sql("CREATE INDEX idx_expenses_date ON expenses(date)")
                    db.exec_driver_sql("INSERT INTO expenses VALUES(1, 1234, '2026-01-01', '', 1), (2, 100, '2026-01-02', '', 1)")
                    db.exec_driver_sql("DELETE FROM expenses WHERE id=2")
                    db.exec_driver_sql("PRAGMA user_version = 1")
            main.prepare_database(folder / "check.db", engine, main.Base.metadata)
            with engine.begin() as db:
                self.assertEqual(db.exec_driver_sql("PRAGMA user_version").scalar(), 2)
                row = db.exec_driver_sql("SELECT amount_kopecks, version, category_id FROM expenses").one()
                self.assertEqual(tuple(row), (1234, 1, 1))
                if version == 1:
                    result = db.exec_driver_sql("INSERT INTO expenses(amount_kopecks,date,category_id) VALUES(100,'2026-01-01',1)")
                    self.assertEqual(result.lastrowid, 3)
            engine.dispose()
