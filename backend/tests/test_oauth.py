import importlib.util
import inspect
import unittest
import uuid
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.api.v1 import auth
from app.core import rate_limit
from app.core.config import settings
from app.core.security import decrypt_token
from app.db.session import get_db
from app.models.user import User
from app.services import github_service


def _dependencies(fn):
    return [
        p.default.dependency
        for p in inspect.signature(fn).parameters.values()
        if getattr(p.default, "dependency", None) is not None
    ]


class _Query:
    def __init__(self, session, model):
        self.session = session
        self.model = model
        self.predicates = []

    def filter(self, *exprs):
        self.predicates.extend(exprs)
        return self

    def first(self):
        for row in self.session.rows:
            ok = True
            for expr in self.predicates:
                if hasattr(expr.left, "clauses"):  # func.lower(User.email)
                    actual = (getattr(row, expr.left.clauses.clauses[0].key) or "").lower()
                    ok = ok and actual == str(expr.right.value).lower()
                else:
                    val = getattr(row, expr.left.key, None)
                    ok = ok and (
                        val == expr.right.value
                        or (val is not None and str(val) == str(expr.right.value))
                    )
            if ok:
                return row
        return None


class _Session:
    def __init__(self, users=()):
        self.rows = list(users)

    def query(self, model):
        return _Query(self, model)

    def add(self, obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        self.rows.append(obj)

    def commit(self):
        for row in self.rows:
            if getattr(row, "id", None) is None:
                row.id = uuid.uuid4()
            if getattr(row, "is_active", None) is None:
                row.is_active = True

    def rollback(self):
        pass


def _make_client(session):
    app = FastAPI()
    app.include_router(auth.router, prefix="/auth")
    app.dependency_overrides[get_db] = lambda: session
    return app, TestClient(app, raise_server_exceptions=False)


def _start(app, client, provider="google", private=False, link_user=None):
    app.dependency_overrides[auth.get_optional_user] = lambda: link_user
    with mock.patch.multiple(
        settings,
        GOOGLE_CLIENT_ID="g-id",
        GOOGLE_CLIENT_SECRET="g-secret",
        GITHUB_CLIENT_ID="gh-id",
        GITHUB_CLIENT_SECRET="gh-secret",
        BACKEND_PUBLIC_URL="https://api.example.com",
        ENVIRONMENT="development",
    ):
        return client.get(
            f"/auth/{provider}/start",
            params={"private_repos": private},
            follow_redirects=False,
        )


class OAuthWiringTest(unittest.TestCase):
    def test_oauth_routes_are_ip_rate_limited(self):
        self.assertIn(auth._oauth_ip_guard, _dependencies(auth.start_oauth))
        self.assertIn(auth._oauth_ip_guard, _dependencies(auth.oauth_callback))

    def test_start_rejects_unknown_or_unconfigured_provider(self):
        rate_limit._store.clear()
        _, client = _make_client(_Session())
        self.assertEqual(client.get("/auth/gitlab/start").status_code, 404)
        with mock.patch.multiple(settings, GOOGLE_CLIENT_ID=None, GOOGLE_CLIENT_SECRET=None):
            res = client.get("/auth/google/start")
            self.assertEqual(res.status_code, 503)


class OAuthFlowTest(unittest.TestCase):
    def setUp(self):
        rate_limit._store.clear()
        auth._OAUTH_STATES.clear()

    def tearDown(self):
        rate_limit._store.clear()
        auth._OAUTH_STATES.clear()

    def test_start_builds_urls_and_sets_state_cookie(self):
        app, client = _make_client(_Session())
        res = _start(app, client, "google")
        self.assertEqual(res.status_code, 200)
        self.assertIn("oauth_state=", res.headers.get("set-cookie", ""))
        q = parse_qs(urlparse(res.json()["authorization_url"]).query)
        self.assertEqual(q["redirect_uri"], ["https://api.example.com/api/v1/auth/google/callback"])
        self.assertEqual(q["scope"], ["openid email profile"])
        self.assertEqual(q["state"][0], client.cookies.get("oauth_state"))

        gh = _start(app, client, "github", private=True)
        gh_q = parse_qs(urlparse(gh.json()["authorization_url"]).query)
        self.assertIn("repo", gh_q["scope"][0])

    def test_callback_state_mismatch_redirects_with_error(self):
        _, client = _make_client(_Session())
        res = client.get(
            "/auth/google/callback",
            params={"code": "abc", "state": "forged"},
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 302)
        self.assertIn("oauth_error=", res.headers["location"])
        self.assertTrue(res.headers["location"].startswith(settings.FRONTEND_URL))

    def _complete(self, session, provider="google", private=False, link_user=None, identity=None):
        app, client = _make_client(session)
        start = _start(app, client, provider, private=private, link_user=link_user)
        self.assertEqual(start.status_code, 200)
        state = client.cookies.get("oauth_state")
        with mock.patch.multiple(
            settings, FRONTEND_URL="https://app.example.com", ENVIRONMENT="production"
        ), mock.patch.object(
            auth, "_fetch_oauth_identity",
            return_value=identity or ("prov-123", "dev@example.com", True, None, False),
        ):
            res = client.get(
                f"/auth/{provider}/callback",
                params={"code": "oauth-code", "state": state},
                follow_redirects=False,
            )
        return res, client, state

    def test_new_google_user_created_without_password_and_logged_in(self):
        session = _Session()
        res, client, state = self._complete(session)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["location"], "https://app.example.com/?oauth=success")
        self.assertIn("refresh_token=", res.headers.get("set-cookie", ""))
        self.assertIsNone(session.rows[0].hashed_password)
        self.assertEqual(session.rows[0].google_sub, "prov-123")
        self.assertNotIn(state, auth._OAUTH_STATES)

        # Replay of same state is rejected even though browser cookie still exists.
        replay = client.get(
            "/auth/google/callback",
            params={"code": "oauth-code", "state": state},
            follow_redirects=False,
        )
        self.assertIn("oauth_error=", replay.headers["location"])

    def test_verified_email_links_existing_password_account(self):
        existing = User(email="Dev@example.com", hashed_password="hash")
        session = _Session([existing])
        res, _, _ = self._complete(session)
        self.assertNotIn("oauth_error", res.headers["location"])
        self.assertEqual(len(session.rows), 1)
        self.assertEqual(existing.google_sub, "prov-123")

    def test_provider_id_match_wins_over_changed_email(self):
        existing = User(email="old@example.com", hashed_password="hash", google_sub="prov-123")
        session = _Session([existing])
        res, _, _ = self._complete(
            session, identity=("prov-123", "new-email@example.com", True, None, False)
        )
        self.assertNotIn("oauth_error", res.headers["location"])
        self.assertEqual(len(session.rows), 1)
        self.assertEqual(existing.email, "old@example.com")

    def test_unverified_email_is_rejected(self):
        session = _Session()
        res, _, _ = self._complete(
            session, identity=("prov-123", "dev@example.com", False, None, False)
        )
        self.assertIn("oauth_error=", res.headers["location"])
        self.assertEqual(len(session.rows), 0)

    def test_github_private_connect_links_logged_in_user_and_encrypts_token(self):
        me = User(id=uuid.uuid4(), email="me@corp.example", hashed_password="hash")
        session = _Session([me])
        res, _, _ = self._complete(
            session,
            provider="github",
            private=True,
            link_user=me,
            identity=("98765", "other-gh-email@example.com", True, "gho_secret", True),
        )
        self.assertEqual(
            res.headers["location"], "https://app.example.com/?oauth=success&connected=github"
        )
        self.assertEqual(len(session.rows), 1)
        self.assertEqual(me.github_id, "98765")
        self.assertTrue(me.github_private_access)
        self.assertNotIn("gho_secret", me.github_token_encrypted)
        self.assertEqual(decrypt_token(me.github_token_encrypted), "gho_secret")

    def test_github_private_connect_rejects_github_id_owned_by_other_user(self):
        owner = User(id=uuid.uuid4(), email="a@example.com", github_id="98765")
        me = User(id=uuid.uuid4(), email="b@example.com", hashed_password="hash")
        session = _Session([owner, me])
        res, _, _ = self._complete(
            session,
            provider="github",
            private=True,
            link_user=me,
            identity=("98765", "b@example.com", True, "gho_secret", True),
        )
        self.assertIn("oauth_error=", res.headers["location"])
        self.assertIsNone(me.github_id)


class FetchIdentityTest(unittest.TestCase):
    def _github(self, token_body, user, emails):
        class _Resp:
            def __init__(self, data):
                self._data = data

            def raise_for_status(self):
                pass

            def json(self):
                return self._data

        class _Client:
            def __init__(self, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def post(self, url, **kw):
                assert kw["headers"]["Accept"] == "application/json"
                return _Resp(token_body)

            def get(self, url, **kw):
                return _Resp(user if url.endswith("/user") else emails)

        with mock.patch.multiple(
            settings, GITHUB_CLIENT_ID="gh-id", GITHUB_CLIENT_SECRET="gh-secret"
        ), mock.patch.object(auth.httpx, "Client", _Client):
            return auth._fetch_oauth_identity("github", "code")

    def test_github_picks_verified_primary_over_unverified_primary(self):
        uid, email, verified, token, private = self._github(
            {"access_token": "gho_tok", "scope": "read:user,user:email,repo"},
            {"id": 42, "email": "unverified-primary@example.com"},
            [
                {"email": "unverified-primary@example.com", "primary": True, "verified": False},
                {"email": "Verified@Example.com", "primary": False, "verified": True},
            ],
        )
        self.assertEqual((uid, email, verified, token, private),
                         ("42", "verified@example.com", True, "gho_tok", True))

    def test_github_without_verified_email_or_repo_scope(self):
        uid, email, verified, token, private = self._github(
            {"access_token": "gho_tok", "scope": "read:user,user:email"},
            {"id": 43, "email": "only-unverified@example.com"},
            [{"email": "only-unverified@example.com", "primary": True, "verified": False}],
        )
        self.assertEqual(email, "")
        self.assertFalse(verified)
        self.assertFalse(private)


class PasswordAndCloneSafetyTest(unittest.TestCase):
    def setUp(self):
        rate_limit._store.clear()

    def tearDown(self):
        rate_limit._store.clear()

    def test_password_login_for_oauth_only_account_returns_400_not_500(self):
        user = User(id=uuid.uuid4(), email="oauth@example.com", hashed_password=None)
        _, client = _make_client(_Session([user]))
        res = client.post(
            "/auth/login", data={"username": "oauth@example.com", "password": "whatever123"}
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("Google/GitHub", res.json()["detail"])

    def test_clone_repo_passes_token_via_askpass_not_url(self):
        captured = {}

        def fake_clone(url, path, **kwargs):
            captured.update(url=url, env=kwargs.get("env", {}))
            script = Path(captured["env"]["GIT_ASKPASS"])
            assert script.exists()
            assert "gho_topsecret" not in script.read_text()
            return object()

        with mock.patch("app.services.github_service.git.Repo.clone_from", side_effect=fake_clone):
            github_service._clone_repo(
                "https://github.com/org/private.git", Path("/tmp/x"), "gho_topsecret"
            )

        self.assertEqual(captured["url"], "https://github.com/org/private.git")
        self.assertNotIn("gho_topsecret", captured["url"])
        self.assertEqual(captured["env"]["GH_TOKEN"], "gho_topsecret")
        # Temp askpass directory is cleaned up afterwards.
        self.assertFalse(Path(captured["env"]["GIT_ASKPASS"]).exists())

    def test_migration_adds_nullable_password_and_oauth_columns(self):
        path = (
            Path(__file__).resolve().parents[1]
            / "alembic/versions/e2b4c6d80f13_add_oauth_columns_to_users.py"
        )
        spec = importlib.util.spec_from_file_location("oauth_migration", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.down_revision, "d8e2a91c4f17")

        engine = create_engine("sqlite://")
        with engine.begin() as conn:
            conn.execute(
                text("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY, hashed_password VARCHAR(255) NOT NULL)")
            )
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mod.upgrade()
            cols = {c["name"]: c for c in sa.inspect(conn).get_columns("users")}
            self.assertTrue(cols["hashed_password"]["nullable"])
            for name in ("google_sub", "github_id", "github_token_encrypted", "github_private_access"):
                self.assertIn(name, cols)
            conn.execute(text("INSERT INTO users (id, hashed_password) VALUES ('u1', NULL)"))
            conn.execute(text("DELETE FROM users WHERE id = 'u1'"))
            with Operations.context(ctx):
                mod.downgrade()
            cols = {c["name"] for c in sa.inspect(conn).get_columns("users")}
            self.assertNotIn("google_sub", cols)
