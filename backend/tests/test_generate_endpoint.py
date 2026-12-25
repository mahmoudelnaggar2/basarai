"""Behaviour of POST /brands/{brand_id}/generate, seen from outside.

Only the edges are faked: the signed-in User, the Supabase client (database,
storage and Vault) and the Provider calls. Nothing here names the code that
does the work in between, so that code can move without touching these tests.
"""

import asyncio
import base64
import functools
import io
import json
import time
from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from google import genai
from PIL import Image

from app.core import supabase as supabase_module
from app.core.auth import User, get_current_user
from app.main import app

USER_ID = "aaaaaaaa-0000-0000-0000-000000000001"
OTHER_USER_ID = "aaaaaaaa-0000-0000-0000-000000000002"
BRAND_ID = "bbbbbbbb-0000-0000-0000-000000000001"
OTHER_BRAND_ID = "bbbbbbbb-0000-0000-0000-000000000002"
MISSING_BRAND_ID = "bbbbbbbb-0000-0000-0000-000000000003"
LOGO_PATH = f"brands/{BRAND_ID}/logo.png"
PROMPT = "A quiet reading corner"

RED = (255, 0, 0)
BLUE = (0, 0, 255)

COMPLETE_KIT = {
    "brand_id": BRAND_ID,
    "tagline": "Slow mornings",
    "tone": "playful",
    "audience": "Night-shift nurses",
    "colors": ["#112233", "#445566"],
    "avoid_words": "cheap, hurry",
    "status": "complete",
}
KIT_PROMPT_LINES = [
    "=== BRAND IDENTITY ===",
    "Brand: Acme Coffee",
    'Tagline: "Slow mornings"',
    "Visual style: Fun, energetic, and vibrant.",
    "Target audience: Night-shift nurses",
    "Brand colors: #112233, #445566",
    "cheap, hurry",
]

# A different, non-square preset per Provider, so sizes can't match by luck.
PROVIDER_CASES = {
    "openai": SimpleNamespace(
        preset="instagram_story", size=(1080, 1920), model="gpt-image-2",
        secret="openai-test-secret", request_id="req-openai",
    ),
    "gemini": SimpleNamespace(
        preset="facebook_post", size=(1200, 630), model="gemini-3-pro-image-preview",
        secret="gemini-test-secret", request_id="req-gemini",
    ),
}


def png(size, color) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="PNG")
    return out.getvalue()


# --- Fake Supabase -----------------------------------------------------------


class FakeQuery:
    def __init__(self, backend, table):
        self.backend = backend
        self.table = table
        self.operation = None
        self.payload = None
        self.columns = "*"
        self.filters = {}
        self.row_mode = None

    def select(self, columns="*"):
        self.operation, self.columns = "select", columns
        return self

    def insert(self, payload):
        self.operation, self.payload = "insert", payload
        return self

    def update(self, payload):
        self.operation, self.payload = "update", payload
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def maybe_single(self):
        self.row_mode = "maybe_single"
        return self

    def single(self):
        self.row_mode = "single"
        return self

    def execute(self):
        self.backend.fail_if_broken(f"{self.operation} {self.table}")
        rows = self.backend.tables[self.table]
        if self.operation == "insert":
            row = {
                "image_path": None,
                "provider_request_id": None,
                "error_code": None,
                "error_message": None,
                "completed_at": None,
                "created_at": datetime.now(UTC).isoformat(),
                **self.payload,
            }
            rows.append(row)
            return SimpleNamespace(data=[deepcopy(row)])

        matches = [r for r in rows if all(r.get(k) == v for k, v in self.filters.items())]
        if self.operation == "update":
            for row in matches:
                row.update(self.payload)
            if self.backend.updates_return_no_rows:
                return SimpleNamespace(data=[])
            return SimpleNamespace(data=deepcopy(matches))

        if self.columns != "*":
            names = [name.strip() for name in self.columns.split(",")]
            matches = [{name: r.get(name) for name in names} for r in matches]
        if self.row_mode is None:
            return SimpleNamespace(data=deepcopy(matches))
        if not matches and self.row_mode == "maybe_single":
            return None
        assert len(matches) == 1, f"expected one {self.table} row, got {len(matches)}"
        return SimpleNamespace(data=deepcopy(matches[0]))


class FakeBucket:
    def __init__(self, backend, name):
        self.backend = backend
        self.name = name

    def upload(self, path, content, options):
        self.backend.fail_if_broken("upload")
        assert (self.name, path) not in self.backend.files, "file already exists"
        self.backend.files[(self.name, path)] = SimpleNamespace(
            content=content, options=options
        )

    def download(self, path):
        self.backend.fail_if_broken("download")
        return self.backend.files[(self.name, path)].content


class FakeSupabase:
    """An in-memory database, file storage and Vault behind one client."""

    def __init__(self):
        self.tables = {
            "brands": [
                {
                    "id": BRAND_ID,
                    "owner_user_id": USER_ID,
                    "name": "Acme Coffee",
                    "logo_path": None,
                },
                {
                    "id": OTHER_BRAND_ID,
                    "owner_user_id": OTHER_USER_ID,
                    "name": "Someone Else",
                    "logo_path": None,
                },
            ],
            "brand_kits": [],
            "provider_keys": [
                {
                    "id": f"key-{provider}",
                    "brand_id": BRAND_ID,
                    "provider": provider,
                    "is_active": True,
                    "vault_secret_id": f"vault-{provider}",
                    "last_used_at": None,
                }
                for provider in PROVIDER_CASES
            ],
            "generations": [],
        }
        self.secrets = {f"vault-{p}": case.secret for p, case in PROVIDER_CASES.items()}
        self.files = {}
        self.broken = set()
        self.updates_return_no_rows = False
        self.storage = SimpleNamespace(from_=lambda name: FakeBucket(self, name))

    def fail_if_broken(self, operation):
        if operation in self.broken:
            raise RuntimeError(f"internal detail: {operation} broke")

    def table(self, name):
        return FakeQuery(self, name)

    def rpc(self, name, params):
        assert name == "read_vault_secret"

        def execute():
            self.fail_if_broken("vault")
            return SimpleNamespace(data=self.secrets[params["secret_id"]])

        return SimpleNamespace(execute=execute)

    # Test helpers

    def add_logo(self):
        self.tables["brands"][0]["logo_path"] = LOGO_PATH
        self.files[("brand-assets", LOGO_PATH)] = SimpleNamespace(
            content=png((40, 40), BLUE), options={}
        )

    @property
    def generations(self):
        return self.tables["generations"]

    @property
    def generated_files(self):
        return {key: f for key, f in self.files.items() if "/generations/" in key[1]}

    def key_last_used(self):
        return {k["provider"]: k["last_used_at"] for k in self.tables["provider_keys"]}


# --- Fake Providers ----------------------------------------------------------


class FakeProviders:
    """Stands in for the OpenAI HTTP API and the Gemini SDK client."""

    def __init__(self, backend):
        self.backend = backend
        self.calls = []
        self.image = png((90, 60), RED)
        self.openai_response = None
        self.gemini_error = None
        self.empty = False
        self.hang = False

    def _record(self, **call):
        call["row_status"] = [row["status"] for row in self.backend.generations]
        self.calls.append(SimpleNamespace(**call))

    async def handle_openai(self, request):
        body = json.loads(request.content)
        self._record(
            provider="openai",
            url=str(request.url),
            secret=request.headers["authorization"].removeprefix("Bearer "),
            model=body["model"],
            prompt=body["prompt"],
            shape=body["size"],
            count=body["n"],
        )
        if self.hang:
            await asyncio.sleep(30)
        if self.openai_response is not None:
            return self.openai_response
        data = [] if self.empty else [{"b64_json": base64.b64encode(self.image).decode()}]
        return httpx.Response(200, json={"data": data}, headers={"x-request-id": "req-openai"})

    def gemini_client(self, *, api_key, http_options):
        def generate_content(*, model, contents, config):
            [prompt] = contents
            self._record(
                provider="gemini",
                secret=api_key,
                model=model,
                prompt=prompt,
                shape=config.image_config.aspect_ratio,
            )
            if self.hang:
                # A thread can't be cancelled, so outlast the shortened limit only.
                time.sleep(0.5)
            if self.gemini_error is not None:
                raise self.gemini_error
            part = SimpleNamespace(inline_data=SimpleNamespace(data=self.image))
            content = SimpleNamespace(parts=[] if self.empty else [part])
            return SimpleNamespace(
                candidates=[SimpleNamespace(content=content)], response_id="req-gemini"
            )

        return SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))


@pytest.fixture
def backend(monkeypatch):
    fake = FakeSupabase()
    monkeypatch.setattr(supabase_module, "create_client", lambda *args, **kwargs: fake)
    supabase_module.get_service_client.cache_clear()
    monkeypatch.setitem(
        app.dependency_overrides,
        get_current_user,
        lambda: User(id=USER_ID, email="user@example.com"),
    )
    yield fake
    supabase_module.get_service_client.cache_clear()


@pytest.fixture
def providers(monkeypatch, backend):
    fake = FakeProviders(backend)
    transport = httpx.MockTransport(fake.handle_openai)
    monkeypatch.setattr(
        httpx, "AsyncClient", functools.partial(httpx.AsyncClient, transport=transport)
    )
    monkeypatch.setattr(genai, "Client", fake.gemini_client)
    return fake


@pytest.fixture
def generate(client, backend, providers):
    def post(provider="openai", brand_id=BRAND_ID, **overrides):
        body = {
            "prompt": PROMPT,
            "provider": provider,
            "platform_preset": PROVIDER_CASES[provider].preset,
            "logo_mode": "none",
            **overrides,
        }
        return client.post(f"/brands/{brand_id}/generate", json=body)

    return post


def assert_error(response, status, code, message):
    assert response.status_code == status
    body = response.json()
    UUID(body["error"].pop("request_id"))
    assert body == {"error": {"code": code, "message": message}}


def assert_rejected_early(backend, providers):
    assert backend.generations == []
    assert backend.generated_files == {}
    assert providers.calls == []
    assert set(backend.key_last_used().values()) == {None}


def assert_saved_as_failed(backend, code, message):
    [row] = backend.generations
    assert row["status"] == "failed"
    assert row["error_code"] == code
    assert row["error_message"] == message
    assert row["image_path"] is None
    assert row["completed_at"] is not None
    assert backend.generated_files == {}
    assert set(backend.key_last_used().values()) == {None}


both_providers = pytest.mark.parametrize("provider", list(PROVIDER_CASES))


# --- Success -----------------------------------------------------------------


@both_providers
def test_success_returns_the_finished_generation(generate, backend, provider):
    case = PROVIDER_CASES[provider]
    width, height = case.size

    response = generate(provider)

    assert response.status_code == 200
    [row] = backend.generations
    image_path = f"brands/{BRAND_ID}/generations/{row['id']}.png"
    completed_at = datetime.fromisoformat(row["completed_at"])
    body = response.json()
    assert datetime.fromisoformat(body.pop("created_at")) == datetime.fromisoformat(
        row["created_at"]
    )
    assert datetime.fromisoformat(body.pop("completed_at")) == completed_at
    assert body == {
        "id": row["id"],
        "prompt": PROMPT,
        "provider": provider,
        "model": case.model,
        "platform_preset": case.preset,
        "width": width,
        "height": height,
        "logo_mode": "none",
        "status": "succeeded",
        "image_url": (
            f"{supabase_module.settings.SUPABASE_URL}"
            f"/storage/v1/object/public/brand-assets/{image_path}"
        ),
        "download_filename": (
            f"acme-coffee-{case.preset}-{completed_at:%Y%m%d-%H%M%S}.png"
        ),
        "error_code": None,
        "error_message": None,
    }


@both_providers
def test_success_saves_the_row_and_the_image(generate, backend, provider):
    case = PROVIDER_CASES[provider]
    width, height = case.size

    generate(provider)

    [row] = backend.generations
    image_path = f"brands/{BRAND_ID}/generations/{row['id']}.png"
    UUID(row["id"])
    saved = {k: v for k, v in row.items() if k not in ("id", "created_at", "completed_at")}
    assert saved == {
        "brand_id": BRAND_ID,
        "prompt": PROMPT,
        "provider": provider,
        "model": case.model,
        "platform_preset": case.preset,
        "width": width,
        "height": height,
        "logo_mode": "none",
        "status": "succeeded",
        "image_path": image_path,
        "provider_request_id": case.request_id,
        "error_code": None,
        "error_message": None,
    }
    assert list(backend.generated_files) == [("brand-assets", image_path)]
    stored = backend.generated_files[("brand-assets", image_path)]
    assert stored.options == {"content-type": "image/png", "upsert": "false"}
    image = Image.open(io.BytesIO(stored.content))
    assert (image.format, image.size) == ("PNG", case.size)
    assert image.convert("RGB").getpixel((width // 2, height // 2)) == RED


@both_providers
def test_success_marks_only_the_used_key(generate, backend, provider):
    generate(provider)

    used = backend.key_last_used()
    assert used.pop(provider) is not None
    assert set(used.values()) == {None}


def test_openai_is_asked_for_the_right_image(generate, providers):
    generate("openai")

    [call] = providers.calls
    assert call.url == "https://api.openai.com/v1/images/generations"
    assert call.secret == "openai-test-secret"
    assert call.model == "gpt-image-2"
    assert call.shape == "1024x1536"
    assert call.count == 1
    assert call.row_status == ["processing"]


def test_gemini_is_asked_for_the_right_image(generate, providers):
    generate("gemini")

    [call] = providers.calls
    assert call.provider == "gemini"
    assert call.secret == "gemini-test-secret"
    assert call.model == "gemini-3-pro-image-preview"
    assert call.shape == "16:9"
    assert call.row_status == ["processing"]


# --- Brand Kit ---------------------------------------------------------------


@both_providers
def test_complete_brand_kit_shapes_the_prompt(generate, backend, providers, provider):
    backend.tables["brand_kits"].append(COMPLETE_KIT)

    response = generate(provider)

    assert response.status_code == 200
    [call] = providers.calls
    for line in KIT_PROMPT_LINES:
        assert line in call.prompt
    assert call.prompt.endswith(f"=== IMAGE REQUEST ===\n{PROMPT}")
    # The User's own words are saved, not the composed prompt.
    assert backend.generations[0]["prompt"] == response.json()["prompt"] == PROMPT


@both_providers
@pytest.mark.parametrize(
    "kits",
    [
        pytest.param([], id="no-kit"),
        pytest.param([{**COMPLETE_KIT, "status": "in_progress"}], id="incomplete-kit"),
        pytest.param([{**COMPLETE_KIT, "brand_id": OTHER_BRAND_ID}], id="another-brands-kit"),
    ],
)
def test_without_a_complete_brand_kit_the_prompt_has_no_brand(
    generate, backend, providers, provider, kits
):
    backend.tables["brand_kits"].extend(kits)

    response = generate(provider)

    assert response.status_code == 200
    [call] = providers.calls
    for line in KIT_PROMPT_LINES:
        assert line not in call.prompt
    assert "=== COMPOSITION ===" in call.prompt
    assert call.prompt.endswith(f"=== IMAGE REQUEST ===\n{PROMPT}")


# --- Logo --------------------------------------------------------------------


@both_providers
@pytest.mark.parametrize(
    ("logo_mode", "in_prompt", "watermarked"),
    [
        ("none", False, False),
        ("prompt", True, False),
        ("watermark", False, True),
        ("both", True, True),
    ],
)
def test_logo_mode_with_a_logo(
    generate, backend, providers, provider, logo_mode, in_prompt, watermarked
):
    backend.add_logo()

    response = generate(provider, logo_mode=logo_mode)

    assert response.status_code == 200
    assert response.json()["logo_mode"] == logo_mode
    assert ("=== LOGO ===" in providers.calls[0].prompt) == in_prompt
    [stored] = backend.generated_files.values()
    image = Image.open(io.BytesIO(stored.content)).convert("RGB")
    corner = image.getpixel((image.width - 60, image.height - 60))
    assert (corner != RED) == watermarked


@pytest.mark.parametrize("logo_mode", ["watermark", "both"])
def test_missing_logo_is_rejected_before_anything_is_saved(
    generate, backend, providers, logo_mode
):
    response = generate(logo_mode=logo_mode)

    assert_error(
        response,
        400,
        "LOGO_REQUIRED",
        "This logo mode requires an uploaded brand logo. "
        "Please upload a logo on the Settings page.",
    )
    assert_rejected_early(backend, providers)


def test_prompt_logo_mode_works_without_a_logo(generate, providers):
    response = generate(logo_mode="prompt")

    assert response.status_code == 200
    assert "=== LOGO ===" not in providers.calls[0].prompt


# --- Early refusals ----------------------------------------------------------


@both_providers
@pytest.mark.parametrize("reason", ["missing", "inactive"])
def test_no_active_provider_key(generate, backend, providers, provider, reason):
    # The other Provider's key stays active and must not be used instead.
    [key] = [k for k in backend.tables["provider_keys"] if k["provider"] == provider]
    if reason == "missing":
        backend.tables["provider_keys"].remove(key)
    else:
        key["is_active"] = False

    response = generate(provider)

    assert_error(
        response,
        400,
        "NO_ACTIVE_KEY",
        f"No active {provider} key for this brand. Add or activate a key on the Keys page.",
    )
    assert_rejected_early(backend, providers)


@pytest.mark.parametrize("brand_id", [OTHER_BRAND_ID, MISSING_BRAND_ID])
def test_another_users_brand_looks_like_a_missing_one(generate, backend, providers, brand_id):
    # A logo mode that would also be refused: ownership must be checked first.
    response = generate(brand_id=brand_id, logo_mode="watermark")

    assert_error(response, 404, "BRAND_NOT_FOUND", "Brand not found")
    assert_rejected_early(backend, providers)


def test_missing_logo_is_reported_before_missing_key(generate, backend):
    backend.tables["provider_keys"].clear()

    response = generate(logo_mode="watermark")

    assert response.json()["error"]["code"] == "LOGO_REQUIRED"


def test_preset_is_required(client, backend, providers):
    response = client.post(
        f"/brands/{BRAND_ID}/generate", json={"prompt": PROMPT, "provider": "openai"}
    )

    assert_error(response, 400, "VALIDATION_ERROR", "Invalid request payload")
    assert_rejected_early(backend, providers)


# --- Provider failures -------------------------------------------------------

SERVER_ERROR_MESSAGE = "The provider service is temporarily unavailable. Please try again."


@pytest.mark.parametrize(
    ("status", "text", "code", "message"),
    [
        (
            401, "bad key", "INVALID_KEY",
            "Your provider key was rejected. Please check your keys.",
        ),
        (
            429, "slow down", "RATE_LIMITED",
            ("The provider is currently rate-limiting your account. "
            "Please try again in a moment."),
        ),
        (
            400, "blocked by safety system", "CONTENT_POLICY",
            ("The provider refused this prompt due to its content policy. "
            "Please try a different description."),
        ),
        (503, "oops", "PROVIDER_SERVER_ERROR", SERVER_ERROR_MESSAGE),
    ],
)
def test_openai_failure(generate, backend, providers, status, text, code, message):
    providers.openai_response = httpx.Response(status, text=text)

    response = generate("openai")

    assert_error(response, 502, code, message)
    assert_saved_as_failed(backend, code, message)
    assert len(providers.calls) == 1


def test_gemini_failure(generate, backend, providers):
    providers.gemini_error = ValueError("internal detail")

    response = generate("gemini")

    assert_error(response, 502, "PROVIDER_SERVER_ERROR", SERVER_ERROR_MESSAGE)
    assert_saved_as_failed(backend, "PROVIDER_SERVER_ERROR", SERVER_ERROR_MESSAGE)
    assert len(providers.calls) == 1


@both_providers
def test_provider_returns_no_image(generate, backend, providers, provider):
    providers.empty = True

    response = generate(provider)

    message = "The provider returned no image. Please try again."
    assert_error(response, 502, "EMPTY_RESPONSE", message)
    assert_saved_as_failed(backend, "EMPTY_RESPONSE", message)


@both_providers
def test_provider_that_hangs_times_out(monkeypatch, generate, backend, providers, provider):
    """The real 120-second limit is kept, but shortened while the test runs."""
    real_wait_for = asyncio.wait_for

    def short_wait_for(awaitable, timeout):
        return real_wait_for(awaitable, 0.1 if timeout == 120.0 else timeout)

    monkeypatch.setattr(asyncio, "wait_for", short_wait_for)
    providers.hang = True

    response = generate(provider)

    message = "The request took too long to complete. Please try again."
    assert_error(response, 502, "TIMEOUT", message)
    assert_saved_as_failed(backend, "TIMEOUT", message)


# --- Unexpected errors -------------------------------------------------------


@pytest.mark.parametrize("broken", ["vault", "download", "upload"])
def test_unexpected_error_is_saved_and_hides_details(generate, backend, broken):
    backend.add_logo()
    backend.broken.add(broken)

    response = generate(logo_mode="watermark")

    assert_error(response, 500, "INTERNAL_ERROR", "Something went wrong. Please try again.")
    assert_saved_as_failed(backend, "INTERNAL_ERROR", "Internal error")


def test_failing_to_mark_the_key_as_used_does_not_fail_the_generation(generate, backend):
    backend.broken.add("update provider_keys")

    response = generate()

    assert response.status_code == 200
    assert backend.generations[0]["status"] == "succeeded"


@pytest.mark.parametrize("refetch_works", [True, False])
def test_success_when_the_update_returns_no_row(generate, backend, refetch_works):
    backend.updates_return_no_rows = True
    if not refetch_works:
        backend.broken.add("select generations")

    response = generate()

    assert response.status_code == 200
    [row] = backend.generations
    body = response.json()
    assert body["id"] == row["id"]
    assert body["status"] == "succeeded"
    assert body["prompt"] == PROMPT
    assert (body["width"], body["height"]) == (1080, 1920)
    assert body["image_url"].endswith(row["image_path"])
    assert body["download_filename"].startswith("acme-coffee-instagram_story-")
    expected_created_at = row["created_at"] if refetch_works else row["completed_at"]
    assert datetime.fromisoformat(body["created_at"]) == datetime.fromisoformat(
        expected_created_at
    )
