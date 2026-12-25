"""An in-memory stand-in for the Supabase client, for tests that go through the app."""

import asyncio
import re
from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from postgrest.exceptions import APIError

# What the database fills in when a row is created without it.
ROW_DEFAULTS = {
    "profiles": lambda: {"user_id": str(uuid4()), "agent_access_enabled": True},
    "brands": lambda: {"id": str(uuid4()), "logo_path": None},
    "provider_keys": lambda: {"id": str(uuid4())},
    "generations": lambda: {
        "origin": "web",
        "image_path": None,
        "provider_request_id": None,
        "error_code": None,
        "error_message": None,
        "completed_at": None,
    },
}

# The unique indexes, as (name, the values that must not repeat).
UNIQUE = {
    "profiles": [("profiles_clerk_user_id_key", lambda row: row["clerk_user_id"])],
    "brands": [
        ("uq_brands_owner_name_ci", lambda row: (row["owner_user_id"], row["name"].lower()))
    ],
    "brand_kits": [("brand_kits_pkey", lambda row: row["brand_id"])],
}


class FakeQuery:
    def __init__(self, database, table):
        self._database = database
        self._table = table
        self._operation = "select"
        self._payload = None
        self._conflict = None
        self._columns = "*"
        self._filters = []
        self._negated = False
        self._orders = []
        self._limit = None
        self._single = False

    def select(self, columns="*"):
        self._operation, self._columns = "select", columns
        return self

    def insert(self, payload):
        self._operation, self._payload = "insert", payload
        return self

    def update(self, payload):
        self._operation, self._payload = "update", payload
        return self

    def delete(self):
        self._operation = "delete"
        return self

    def upsert(self, payload, on_conflict, ignore_duplicates=False):
        self._operation, self._payload = "upsert", payload
        self._conflict = (on_conflict, ignore_duplicates)
        return self

    def eq(self, column, value):
        self._filters.append(lambda row: row.get(column) == value)
        return self

    def in_(self, column, values):
        self._filters.append(lambda row: row.get(column) in values)
        return self

    def lt(self, column, value):
        limit = datetime.fromisoformat(value)
        self._filters.append(lambda row: datetime.fromisoformat(row[column]) < limit)
        return self

    def or_(self, filters):
        """Only what history's cursor uses: rows after one row, newest first."""
        after = re.fullmatch(
            r"created_at\.lt\.(.+),and\(created_at\.eq\.(.+),id\.lt\.(.+)\)", filters
        )
        assert after and after[1] == after[2], filters
        last = (datetime.fromisoformat(after[1]), after[3])
        self._filters.append(
            lambda row: (datetime.fromisoformat(row["created_at"]), row["id"]) < last
        )
        return self

    @property
    def not_(self):
        self._negated = True
        return self

    def is_(self, column, value):
        assert (self._negated, value) == (True, "null"), "only not null is supported"
        self._negated = False
        self._filters.append(lambda row: row.get(column) is not None)
        return self

    def order(self, column, desc=False):
        self._orders.append((column, desc))
        return self

    def limit(self, size):
        self._limit = size
        return self

    def maybe_single(self):
        self._single = True
        return self

    def execute(self):
        self._database.note_call()
        self._database.queries.append((self._operation, self._table))
        if self._table in self._database.broken_tables:
            raise RuntimeError(f"internal detail: {self._table} is broken")
        self._check_columns()
        if self._operation != "select" and self._database.before_write:
            self._database.before_write()
        rows = getattr(self, f"_{self._operation}")(self._database.tables[self._table])
        rows = deepcopy(rows)
        if self._single:
            # The real client answers None, not an empty result.
            return SimpleNamespace(data=rows[0]) if rows else None
        return SimpleNamespace(data=rows)

    def _check_columns(self):
        """Naming a column its migration hasn't added yet is an error. `*` isn't."""
        named = self._columns if self._operation == "select" else self._payload or ()
        for column in self._database.missing_columns:
            if column in named:
                raise APIError(
                    {
                        "code": "42703" if self._operation == "select" else "PGRST204",
                        "message": f"column {self._table}.{column} does not exist",
                        "details": None,
                        "hint": None,
                    }
                )

    def _matches(self, rows):
        return [row for row in rows if all(match(row) for match in self._filters)]

    def _select(self, rows):
        matches = self._matches(rows)
        for column, desc in reversed(self._orders):
            matches.sort(key=lambda row: row[column], reverse=desc)
        matches = matches[: self._limit]
        if self._columns != "*":
            names = [name.strip() for name in self._columns.split(",")]
            matches = [{name: row.get(name) for name in names} for row in matches]
        return matches

    def _insert(self, rows):
        now = self._database.now()
        defaults = ROW_DEFAULTS.get(self._table, dict)()
        row = {**defaults, "created_at": now, "updated_at": now, **self._payload}
        self._check_unique(rows, row)
        rows.append(row)
        return [row]

    def _update(self, rows):
        matches = self._matches(rows)
        for row in matches:
            self._check_unique([other for other in rows if other is not row], {**row, **self._payload})
        for row in matches:
            row.update(self._payload, updated_at=self._database.now())
        return matches

    def _delete(self, rows):
        matches = self._matches(rows)
        for row in matches:
            rows.remove(row)
            if self._table == "brands":
                self._database.cascade_brand(row["id"])
        return matches

    def _upsert(self, rows):
        key, ignore_duplicates = self._conflict
        existing = [row for row in rows if row[key] == self._payload[key]]
        if not existing:
            return self._insert(rows)
        if ignore_duplicates:
            return []
        existing[0].update(self._payload, updated_at=self._database.now())
        return existing

    def _check_unique(self, others, row):
        for index, values in UNIQUE.get(self._table, []):
            if any(values(other) == values(row) for other in others):
                raise APIError(
                    {
                        "code": "23505",
                        "message": f'duplicate key value violates unique constraint "{index}"',
                        "details": f"Key {values(row)} already exists.",
                        "hint": None,
                    }
                )


class FakeBucket:
    def __init__(self, database):
        self._database = database

    def upload(self, path, content, options):
        self._database.note_call()
        if self._database.before_upload:
            self._database.before_upload()
        assert path not in self._database.files, "file already exists"
        self._database.files[path] = content

    def download(self, path):
        self._database.note_call()
        return self._database.files[path]

    def remove(self, paths):
        self._database.note_call()
        if self._database.before_remove:
            self._database.before_remove()
        for path in paths:
            self._database.files.pop(path, None)


class FakeSupabase:
    def __init__(self, **tables):
        self.tables = tables
        self.queries = []
        self.broken_tables = set()
        self.missing_columns = set()
        self.vault = {}
        self.before_write = None
        self.files = {}
        self.before_upload = None
        self.before_remove = None
        # False stands for a database without the Agent limit's migration.
        self.has_agent_limit = True
        self.storage = SimpleNamespace(from_=lambda _bucket: FakeBucket(self))
        # True for each call that held up the event loop, and so every request.
        self.calls_on_event_loop = []
        # The app compares creation times with its own clock, so start from now.
        self._now = datetime.now(UTC)

    def table(self, name):
        return FakeQuery(self, name)

    def rpc(self, name, params):
        def execute():
            self.note_call()
            if name == "read_vault_secret":
                return SimpleNamespace(data=self.vault[params["secret_id"]])
            if name == "delete_vault_secret":
                return SimpleNamespace(data=self.vault.pop(params["secret_id"], None))
            if name == "create_agent_generation" and self.has_agent_limit:
                return SimpleNamespace(data=self._create_agent_generation(**params))
            assert name == "insert_vault_secret"
            secret_id = str(uuid4())
            self.vault[secret_id] = params["secret"]
            return SimpleNamespace(data=secret_id)

        return SimpleNamespace(execute=execute)

    def _create_agent_generation(
        self, p_id, p_brand_id, p_daily_limit, p_prompt, p_provider, p_model,
        p_platform_preset, p_width, p_height, p_logo_mode,
    ):
        """What the function in 00019 does, except for simultaneous calls.

        Those are tried against a real database.
        """
        assert p_daily_limit >= 1
        [owner] = [b["owner_user_id"] for b in self.tables["brands"] if b["id"] == p_brand_id]
        now = datetime.fromisoformat(self.now())
        used = sorted(row["used_at"] for row in self.usage if row["user_id"] == owner)
        if len(used) >= p_daily_limit:
            available_at = used[-p_daily_limit] + timedelta(hours=24)
            if available_at > now:
                # Not UTC, because a database may answer in its own timezone.
                return available_at.astimezone(timezone(timedelta(hours=3))).isoformat()
        FakeQuery(self, "generations").insert(
            {
                "id": p_id, "brand_id": p_brand_id, "status": "pending", "prompt": p_prompt,
                "provider": p_provider, "model": p_model, "platform_preset": p_platform_preset,
                "width": p_width, "height": p_height, "logo_mode": p_logo_mode,
                "origin": "agent",
            }
        ).execute()
        self.usage.append({"user_id": owner, "used_at": now})
        return None

    def cascade_brand(self, brand_id):
        for table in ("brand_kits", "provider_keys", "generations"):
            rows = self.tables[table]
            rows[:] = [row for row in rows if row["brand_id"] != brand_id]

    def pass_time(self, **duration):
        self._now += timedelta(**duration)

    def note_call(self):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self.calls_on_event_loop.append(False)
        else:
            self.calls_on_event_loop.append(True)

    @property
    def generations(self):
        return self.tables["generations"]

    @property
    def usage(self):
        return self.tables["agent_generation_usage"]

    def now(self):
        """A clock that never repeats, like the database's updated_at trigger."""
        self._now += timedelta(seconds=1)
        return self._now.isoformat()

    @property
    def writes(self):
        return [query for query in self.queries if query[0] != "select"]
