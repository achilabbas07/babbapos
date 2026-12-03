import asyncio

import server


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *_args):
        return self

    async def to_list(self, length=None):
        return self.rows[:length] if length else list(self.rows)


class FakeCollection:
    def __init__(self, rows=None, failure=None):
        self.rows = rows or []
        self.failure = failure
        self.inserted = []
        self.query = None

    async def insert_one(self, doc):
        if self.failure:
            raise self.failure
        self.inserted.append(doc)

    def find(self, query):
        self.query = query
        if "$or" in query:
            matching_ids = {
                condition.get("fromTableId", condition.get("toTableId"))
                for condition in query["$or"]
            }
            rows = [
                row for row in self.rows
                if row.get("fromTableId") in matching_ids or row.get("toTableId") in matching_ids
            ]
        elif "_id" in query and "$in" in query["_id"]:
            matching_ids = set(query["_id"]["$in"])
            rows = [row for row in self.rows if row["_id"] in matching_ids]
        else:
            rows = self.rows
        return FakeCursor(rows)


class FakeDB:
    def __init__(self, activity_logs, tables):
        self.table_activity_logs = activity_logs
        self.tables = tables


def test_record_table_activity_keeps_failures_from_escaping(monkeypatch):
    logs = FakeCollection(failure=RuntimeError("database unavailable"))
    monkeypatch.setattr(server, "db", FakeDB(logs, FakeCollection()))
    user = server.User(id="USR-1", name="Kasir", role="kasir")

    asyncio.run(server.record_table_activity("MOVE_TABLE", user, "BILL-1", "T1", "T2"))

    assert logs.inserted == []


def test_record_table_activity_persists_actor_and_table_context(monkeypatch):
    logs = FakeCollection()
    monkeypatch.setattr(server, "db", FakeDB(logs, FakeCollection()))
    user = server.User(id="USR-1", name="Kasir", role="kasir")

    asyncio.run(server.record_table_activity("MOVE_TABLE", user, "BILL-1", "T1", "T2"))

    assert len(logs.inserted) == 1
    event = logs.inserted[0]
    assert event["type"] == "MOVE_TABLE"
    assert event["userId"] == "USR-1"
    assert event["userName"] == "Kasir"
    assert event["billId"] == "BILL-1"
    assert event["fromTableId"] == "T1"
    assert event["toTableId"] == "T2"


def test_list_table_activity_logs_returns_matching_rows_and_table_names(monkeypatch):
    logs = FakeCollection(rows=[{
        "_id": "LOG-1",
        "type": "MERGE_BILL",
        "timestamp": "2026-12-03T10:00:00+00:00",
        "userName": "Kasir",
        "billId": "BILL-1",
        "sourceBillId": "BILL-2",
        "fromTableId": "T2",
        "toTableId": "T1",
    }])
    tables = FakeCollection(rows=[
        {"_id": "T1", "name": "Meja 1"},
        {"_id": "T2", "name": "Meja 2"},
    ])
    monkeypatch.setattr(server, "db", FakeDB(logs, tables))

    rows = asyncio.run(server.list_table_activity_logs("T1", _=None))

    assert rows == [{
        "id": "LOG-1",
        "type": "MERGE_BILL",
        "timestamp": "2026-12-03T10:00:00+00:00",
        "userName": "Kasir",
        "billId": "BILL-1",
        "sourceBillId": "BILL-2",
        "fromTableId": "T2",
        "fromTableName": "Meja 2",
        "toTableId": "T1",
        "toTableName": "Meja 1",
    }]
    assert logs.query == {"$or": [{"fromTableId": "T1"}, {"toTableId": "T1"}]}
