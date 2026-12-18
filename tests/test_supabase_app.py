"""Supabase sign-in on the hosted app, against a fake Supabase that counts every call."""

from __future__ import annotations

import sys
import time
import types
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / "app" / "streamlit_app.py"


class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class AuthError(Exception):
    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


class Fake:
    """What the fake Supabase knows and every call made to it."""

    def __init__(self):
        self.calls: list = []
        self.role = "lead"
        self.user_exists = True
        self.sign_in_error: Exception | None = None

    def create_client(self, url, key):
        self.calls.append("create_client")
        return Client(self)


class Query:
    def __init__(self, fake):
        self.fake = fake

    def select(self, *a):
        return self

    def eq(self, *a):
        return self

    def limit(self, *a):
        return self

    def execute(self):
        self.fake.calls.append("profiles")
        return Obj(data=[{"role": self.fake.role}] if self.fake.role else [])


class Auth:
    def __init__(self, fake):
        self.fake = fake

    def set_session(self, access, refresh):
        self.fake.calls.append("set_session")

    def get_user(self):
        self.fake.calls.append("get_user")
        return Obj(user=Obj(id="u1", email="asha@example.org") if self.fake.user_exists else None)

    def get_session(self):
        return Obj(access_token="access-2", refresh_token="refresh-2")

    def sign_in_with_password(self, details):
        self.fake.calls.append("sign_in")
        if self.fake.sign_in_error:
            raise self.fake.sign_in_error
        return Obj(session=Obj(access_token="access-1", refresh_token="refresh-1"),
                   user=Obj(id="u1", email=details["email"]))

    def sign_out(self, *a):
        self.fake.calls.append("sign_out")

    def reset_password_for_email(self, email, options):
        self.fake.calls.append(("reset", options["redirect_to"]))


class Client:
    def __init__(self, fake):
        self.auth = Auth(fake)
        self.fake = fake

    def table(self, name):
        return Query(self.fake)


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    module = types.ModuleType("fake_supabase_for_tests")
    module.create_client = f.create_client
    monkeypatch.setitem(sys.modules, "fake_supabase_for_tests", module)
    return f


def page() -> AppTest:
    """The app's real sign-in code with the fake Supabase, and nothing else."""
    src = APP.read_text(encoding="utf-8")
    helpers = src[src.index("# A checked sign-in is trusted"):src.index("\nSAMPLES = {")]
    start = src.index("def sign_in() -> bool:")
    sign_in = src[start:src.index("\n# ----", start)]
    script = ("import sys\nimport time\nimport streamlit as st\n"
              "from fake_supabase_for_tests import create_client\n\n"
              f"{helpers}\n\n{sign_in}\n\n"
              "if sign_in():\n    st.success('Signed in as ' + st.session_state['user'])\n")
    at = AppTest.from_string(script, default_timeout=30)
    at.secrets["SUPABASE_URL"] = "https://project.example"
    at.secrets["SUPABASE_KEY"] = "test-key"
    return at


def signed_in(fake) -> AppTest:
    at = page()
    at.session_state["sb_access_token"], at.session_state["sb_refresh_token"] = "a", "r"
    at.run()
    assert at.success and "get_user" in fake.calls
    return at


def test_a_signed_in_reviewer_is_checked_once_not_on_every_click(fake):
    at = signed_in(fake)
    first = len(fake.calls)
    for _ in range(5):
        at.run()
    assert len(fake.calls) == first  # five clicks, no trips to Supabase
    at.session_state["sb_checked_at"] = time.monotonic() - 301
    at.run()
    assert len(fake.calls) > first and at.success  # checked again after five minutes


def test_a_removed_reviewer_loses_access_at_the_next_check(fake):
    at = signed_in(fake)
    fake.role = None
    at.session_state["sb_checked_at"] = time.monotonic() - 301
    at.run()
    assert not at.success
    assert "user" not in at.session_state and "sb_client" not in at.session_state


def sign_in_with(at: AppTest, email: str, password: str) -> AppTest:
    at.run()
    next(t for t in at.text_input if t.label == "Email").input(email)
    next(t for t in at.text_input if t.label == "Password").input(password)
    next(b for b in at.button if b.label == "Sign in").click()
    return at.run()


def test_signing_in_counts_as_the_first_check(fake):
    at = sign_in_with(page(), "asha@example.org", "a long password")
    assert at.success
    calls = len(fake.calls)
    at.run()
    assert len(fake.calls) == calls


def test_a_wrong_password_says_so_plainly(fake):
    fake.sign_in_error = AuthError("Invalid login credentials", "invalid_credentials")
    at = sign_in_with(page(), "asha@example.org", "wrong")
    assert [e.value for e in at.error] == ["That email and password don't match."]


def test_other_failures_show_no_internals(fake, capsys):
    fake.sign_in_error = RuntimeError("could not reach db.secret-project.example:5432")
    at = sign_in_with(page(), "asha@example.org", "a long password")
    shown = " ".join(e.value for e in at.error)
    assert "Sign-in failed" in shown and "secret-project" not in shown
    assert "RuntimeError" not in shown


def test_the_reset_link_leads_to_the_site_not_localhost(fake):
    at = page()
    at.secrets["SITE_URL"] = "https://fraudlensdoc2026.streamlit.app/"
    at.run()
    next(t for t in at.text_input if t.label == "Email for password recovery").input("a@x.org")
    next(b for b in at.button if b.label == "Send reset link").click()
    at.run()
    assert ("reset", "https://fraudlensdoc2026.streamlit.app") in fake.calls
