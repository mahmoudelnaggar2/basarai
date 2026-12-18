import time
from types import SimpleNamespace
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from jwt import PyJWKClientConnectionError, PyJWKClientError

import app.core.auth as auth_mod
from app.config import settings
from app.core.auth import get_current_user

ISSUER = settings.CLERK_ISSUER
AZP = settings.CLERK_AUTHORIZED_PARTIES.split(",")[0].strip()
CLERK_SUB = "user_2abcTEST"
PROFILE_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
_MISSING = object()


@pytest.fixture
def private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def patch_jwks(monkeypatch, private_key):
    class FakeSigningKey:
        key = private_key.public_key()

    monkeypatch.setattr(
        auth_mod._jwks_client,
        "get_signing_key_from_jwt",
        lambda _token: FakeSigningKey(),
    )
    return private_key


def make_token(private_key, algorithm="RS256", **overrides):
    now = int(time.time())
    payload = {
        "sub": CLERK_SUB,
        "email": "user@example.com",
        "iss": ISSUER,
        "azp": AZP,
        "iat": now,
        "nbf": now - 1,
        "exp": now + 3600,
    }
    for key, value in overrides.items():
        if value is _MISSING:
            payload.pop(key, None)
        else:
            payload[key] = value
    return jwt.encode(payload, private_key, algorithm=algorithm)


def _credentials(token: str) -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def _call(token: str):
    return get_current_user(credentials=_credentials(token))


PROFILE = {"clerk_user_id": CLERK_SUB, "user_id": PROFILE_ID}
OTHER = {"clerk_user_id": "user_other", "user_id": str(uuid4())}


class FakeQuery:
    def __init__(self, client):
        self.client = client
        self.columns = None
        self.filters = []
        self.pending = None

    def select(self, columns):
        assert self.columns is None and self.pending is None
        self.columns = [name.strip() for name in columns.split(",")]
        assert set(self.columns) <= PROFILE.keys()
        return self

    def eq(self, column, value):
        assert self.columns and column in PROFILE
        self.filters.append((column, value))
        return self

    def upsert(self, row, *, on_conflict="user_id", ignore_duplicates=False):
        assert self.columns is None and self.pending is None
        assert on_conflict in PROFILE and "clerk_user_id" in row
        assert row.keys() <= PROFILE.keys()
        self.pending = (row, on_conflict, ignore_duplicates)
        return self

    def execute(self):
        if self.pending:
            return SimpleNamespace(data=self.client.write(*self.pending))
        assert self.columns
        return SimpleNamespace(data=[
            {key: row[key] for key in self.columns}
            for row in self.client.rows
            if all(row[key] == value for key, value in self.filters)
        ])


class FakeClient:
    def __init__(self):
        self.rows = [OTHER.copy()]
        self.concurrent_insert = None

    def table(self, name):
        assert name == "profiles"
        return FakeQuery(self)

    def write(self, values, conflict, ignore_duplicates):
        if self.concurrent_insert:
            self.rows.append(self.concurrent_insert.copy())
            self.concurrent_insert = None

        candidate = {"user_id": str(uuid4()), **values}
        for row in self.rows:
            if row[conflict] == candidate[conflict]:
                if ignore_duplicates:
                    return []
                row.update(values)
                return [row.copy()]
        self.rows.append(candidate)
        return [candidate.copy()]


@pytest.fixture
def profiles(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(auth_mod, "get_service_client", lambda: client)
    return client


def test_valid_token_returns_internal_uuid(profiles, patch_jwks):
    profiles.rows.append(PROFILE.copy())
    user = _call(make_token(patch_jwks))
    assert user.id == PROFILE_ID
    assert user.email == "user@example.com"
    assert not hasattr(user, "access_token")
    assert "access_token" not in user.model_dump()
    assert profiles.rows == [OTHER, PROFILE]


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"email": _MISSING}, id="missing-email"),
        pytest.param({"iss": "https://other-issuer.example.com"}, id="wrong-issuer"),
        pytest.param(None, id="expired"),
        pytest.param({"azp": _MISSING}, id="missing-azp"),
        pytest.param({"azp": "https://evil.example"}, id="disallowed-azp"),
    ],
)
def test_invalid_claim_returns_401(patch_jwks, profiles, overrides):
    if overrides is None:
        now = int(time.time())
        overrides = {"iat": now - 120, "nbf": now - 120, "exp": now - 60}
    with pytest.raises(HTTPException) as exc:
        _call(make_token(patch_jwks, **overrides))
    assert exc.value.status_code == 401
    assert exc.value.detail["error"]["code"] == "INVALID_TOKEN"


@pytest.fixture
def es_key(monkeypatch):
    es_key = ec.generate_private_key(ec.SECP256R1())

    class FakeSigningKey:
        key = es_key.public_key()

    monkeypatch.setattr(
        auth_mod._jwks_client,
        "get_signing_key_from_jwt",
        lambda _token: FakeSigningKey(),
    )
    return es_key


def test_es256_with_valid_clerk_claims_returns_401(es_key, profiles):
    profiles.rows.append(PROFILE.copy())
    token = make_token(es_key, algorithm="ES256")
    with pytest.raises(HTTPException) as exc:
        _call(token)
    assert exc.value.status_code == 401
    assert exc.value.detail["error"]["code"] == "INVALID_TOKEN"


def test_supabase_shaped_es256_token_returns_401(es_key):
    token = make_token(
        es_key,
        algorithm="ES256",
        aud="authenticated",
        iss="https://example.supabase.co/auth/v1",
        role="authenticated",
        azp=_MISSING,
    )
    with pytest.raises(HTTPException) as exc:
        _call(token)
    assert exc.value.status_code == 401
    assert exc.value.detail["error"]["code"] == "INVALID_TOKEN"


def test_jwks_unreachable_returns_5xx_not_401(monkeypatch, private_key):
    def boom(_token):
        raise PyJWKClientConnectionError("unable to fetch JWKS")

    monkeypatch.setattr(
        auth_mod._jwks_client,
        "get_signing_key_from_jwt",
        boom,
    )
    with pytest.raises(HTTPException) as exc:
        _call(make_token(private_key))
    assert exc.value.status_code >= 500
    assert exc.value.status_code != 401
    assert exc.value.detail["error"]["code"] != "INVALID_TOKEN"


def test_first_login_creates_profile_for_token_subject(profiles, patch_jwks):
    user = _call(make_token(patch_jwks))
    assert str(UUID(user.id)) == user.id
    assert user.id != OTHER["user_id"]
    assert profiles.rows == [OTHER, {"clerk_user_id": CLERK_SUB, "user_id": user.id}]


def test_concurrent_first_login_preserves_winner(profiles, patch_jwks):
    profiles.concurrent_insert = PROFILE
    user = _call(make_token(patch_jwks))
    assert user.id == PROFILE_ID
    assert profiles.rows == [OTHER, PROFILE]


def test_malformed_token_returns_401_not_500():
    # No JWKS patch: a malformed bearer must fail before any network/JWKS work.
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="garbage")
    with pytest.raises(HTTPException) as exc:
        get_current_user(creds)
    assert exc.value.status_code == 401
    assert exc.value.detail["error"]["code"] == "INVALID_TOKEN"


def test_unknown_kid_returns_401_not_503(monkeypatch, private_key):
    def raise_lookup(_token):
        raise PyJWKClientError('Unable to find a signing key that matches: "kid"')

    monkeypatch.setattr(
        auth_mod._jwks_client, "get_signing_key_from_jwt", raise_lookup
    )
    with pytest.raises(HTTPException) as exc:
        _call(make_token(private_key))
    assert exc.value.status_code == 401
    assert exc.value.detail["error"]["code"] == "INVALID_TOKEN"
