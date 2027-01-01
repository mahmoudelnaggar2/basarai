"""Every preset the app offers must exist in the database's platform_preset_t."""

import re
from pathlib import Path

import pytest

from app.models.generation import PlatformPresetEnum
from app.services.presets import PLATFORM_PRESETS

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = REPO_ROOT / "supabase" / "migrations"
FRONTEND_PRESETS = REPO_ROOT / "frontend" / "lib" / "presets.ts"

_SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_CREATE_TYPE = re.compile(
    r"CREATE\s+TYPE\s+(?:public\.)?platform_preset_t\s+AS\s+ENUM\s*\((.*?)\)",
    re.IGNORECASE | re.DOTALL,
)
_ADD_VALUE = re.compile(
    r"ALTER\s+TYPE\s+(?:public\.)?platform_preset_t\s+ADD\s+VALUE\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?'([^']+)'",
    re.IGNORECASE,
)


def migration_presets() -> set[str]:
    sql = "\n".join(
        _SQL_COMMENT.sub("", path.read_text(encoding="utf-8"))
        for path in sorted(MIGRATIONS_DIR.glob("*.sql"))
    )
    created = _CREATE_TYPE.search(sql)
    assert created, "No migration creates platform_preset_t"
    return set(re.findall(r"'([^']+)'", created.group(1))) | set(_ADD_VALUE.findall(sql))


def frontend_presets() -> set[str]:
    source = FRONTEND_PRESETS.read_text(encoding="utf-8")
    details = re.search(r"PLATFORM_PRESETS\b[^=]*=\s*\{(.*?)\n\}", source, re.DOTALL)
    groups = re.search(r"PRESETS_BY_PLATFORM\b[^=]*=\s*\{(.*?)\n\}", source, re.DOTALL)
    assert details and groups, "Could not find the preset maps in presets.ts"
    detail_keys = set(re.findall(r"^\s*'?(\w+)'?\s*:\s*\{", details.group(1), re.MULTILINE))
    grouped = {
        preset
        for presets in re.findall(r"\[(.*?)\]", groups.group(1), re.DOTALL)
        for preset in re.findall(r"'(\w+)'", presets)
    }
    assert detail_keys and grouped, "Could not read any presets from presets.ts"
    return detail_keys | grouped


@pytest.mark.parametrize(
    "offered_presets",
    [
        pytest.param(lambda: {p.value for p in PlatformPresetEnum}, id="backend-enum"),
        pytest.param(lambda: set(PLATFORM_PRESETS), id="backend-presets-map"),
        pytest.param(frontend_presets, id="frontend-presets"),
    ],
)
def test_migrations_define_every_offered_preset(offered_presets):
    missing = offered_presets() - migration_presets()
    assert not missing, f"Not in platform_preset_t: {sorted(missing)}"


def test_existing_generations_and_the_web_have_the_web_origin():
    sql = _SQL_COMMENT.sub(
        "", (MIGRATIONS_DIR / "00018_add_generation_origin.sql").read_text(encoding="utf-8")
    )

    assert re.search(r"ENUM \('web', 'agent'\)", sql)
    assert re.search(r"ADD COLUMN origin generation_origin_t NOT NULL DEFAULT 'web'", sql)
