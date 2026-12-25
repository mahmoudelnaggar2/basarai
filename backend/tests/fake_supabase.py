"""An in-memory stand-in for the Supabase client, for tests that go through the app."""

from copy import deepcopy
from types import SimpleNamespace


class FakeQuery:
    def __init__(self, database, table):
        self._database = database
        self._table = table
        self._operation = "select"
        self._payload = None
        self._columns = "*"
        self._filters = []
        self._order = None

    def select(self, columns="*"):
        self._operation, self._columns = "select", columns
        return self

    def upsert(self, payload, on_conflict, ignore_duplicates):
        assert ignore_duplicates
        self._operation, self._payload = "upsert", (payload, on_conflict)
        return self

    def eq(self, column, value):
        self._filters.append(lambda row: row.get(column) == value)
        return self

    def in_(self, column, values):
        self._filters.append(lambda row: row.get(column) in values)
        return self

    def order(self, column, desc=False):
        self._order = (column, desc)
        return self

    def execute(self):
        self._database.queries.append((self._operation, self._table))
        if self._table in self._database.broken_tables:
            raise RuntimeError(f"internal detail: {self._table} is broken")
        rows = self._database.tables[self._table]
        if self._operation == "upsert":
            payload, key = self._payload
            if not any(row[key] == payload[key] for row in rows):
                rows.append({"user_id": f"created-{payload[key]}", **payload})
            return SimpleNamespace(data=[])

        matches = [row for row in rows if all(match(row) for match in self._filters)]
        if self._order:
            column, desc = self._order
            matches.sort(key=lambda row: row[column], reverse=desc)
        if self._columns != "*":
            names = [name.strip() for name in self._columns.split(",")]
            matches = [{name: row.get(name) for name in names} for row in matches]
        return SimpleNamespace(data=deepcopy(matches))


class FakeSupabase:
    def __init__(self, **tables):
        self.tables = tables
        self.queries = []
        self.broken_tables = set()

    def table(self, name):
        return FakeQuery(self, name)
