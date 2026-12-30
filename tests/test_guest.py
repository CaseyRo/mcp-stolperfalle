"""The guest key: what another organisation can read and write (guest.py)."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from dotenv import dotenv_values
from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import SecretStr

from stolperfalle.auth import BearerTokenVerifier, create_bearer_only_auth
from stolperfalle.config import Settings, settings
from stolperfalle.guest import current_guest
from stolperfalle.server import mcp

KU = {"detail": "why", "action": "do it", "domains": ["docker"], "kind": "pitfall"}


@pytest.fixture
async def as_guest(monkeypatch):
    """Call it to switch the request to the guest key; as_guest(False) switches back."""
    monkeypatch.setattr(settings, "guest_org", "acme")
    monkeypatch.setattr(settings, "guest_blocked_terms", "ClientCo, Jane Doe")

    # Tokens as the real provider hands them over: MultiAuth rewrites client_id.
    auth = create_bearer_only_auth("main", "http://localhost", guest_key="guest")
    tokens = {True: await auth.verify_token("guest"), False: await auth.verify_token("main")}

    def switch(on=True):
        token = tokens[on]
        monkeypatch.setattr("stolperfalle.guest.get_access_token", lambda: token)

    return switch


def _ids(result):
    return {r["id"] for r in result["results"]}


async def test_the_key_decides_who_the_caller_is(monkeypatch):
    monkeypatch.setattr(settings, "guest_org", "acme")
    verifier = BearerTokenVerifier("main", "guest")
    assert (await verifier.verify_token("guest")).scopes == ["acme"]
    assert (await verifier.verify_token("main")).scopes == ["all"]
    assert await verifier.verify_token("other") is None
    assert await BearerTokenVerifier("main").verify_token("") is None  # no guest configured


async def test_only_the_guest_key_is_the_guest(as_guest):
    as_guest()
    assert current_guest() == "acme"
    as_guest(False)
    assert current_guest() is None


@pytest.mark.parametrize("key", ["", "g"])
@pytest.mark.parametrize("org", ["all", " all "])
def test_guest_org_must_not_be_the_owner_scope(key, org):
    with pytest.raises(ValueError, match="owner key"):
        Settings(mcp_stolperfalle_guest_api_key=SecretStr(key), guest_org=org,
                 guest_blocked_terms="x").ensure_guest_key()


@pytest.mark.parametrize("extra", [{}, {"guest_org": "acme"}, {"guest_blocked_terms": "x"},
                                   {"guest_org": " ", "guest_blocked_terms": "x"}])
def test_half_configured_guest_does_not_start(extra):
    with pytest.raises(ValueError, match="GUEST_ORG"):
        Settings(mcp_stolperfalle_guest_api_key=SecretStr("g"), **extra).ensure_guest_key()


def test_no_comment_in_the_example_file_becomes_a_value():
    # A comment after an empty value is read as the value: a public "key", or browser login on.
    example = dotenv_values(Path(__file__).parents[1] / ".env.example")
    assert [name for name, value in example.items() if value.startswith("#")] == []


def test_guest_key_must_differ_from_the_main_key():
    with pytest.raises(ValueError, match="differ"):
        Settings(mcp_stolperfalle_guest_api_key=SecretStr("k"), mcp_stolperfalle_api_key=SecretStr("k"),
                 guest_org="acme", guest_blocked_terms="x").ensure_guest_key()


async def test_guest_ku_carries_its_org_and_tag(store, as_guest):
    as_guest()
    ku = (await store.propose(summary="compose port binding", **KU))["ku"]
    assert (ku["owner_org"], ku["domains"]) == ("acme", ["docker", "acme"])
    as_guest(False)
    assert ku["id"] in _ids(await store.query("compose port", domain=["acme"]))
    home = (await store.propose(summary="another compose port", **KU))["ku"]
    assert home["owner_org"] == store.install_did
    assert home["id"] not in _ids(await store.query("compose port", domain=["acme"]))


async def test_guest_cannot_reach_a_home_ku_that_names_a_blocked_term(store, as_guest):
    as_guest(False)
    open_ku = (await store.propose(summary="compose port binding", **KU))["ku"]["id"]
    secret = [
        (await store.propose(**{**KU, "summary": "compose port", **field}))["ku"]["id"]
        for field in ({"detail": "seen at CLIENTCO"}, {"domains": ["clientco"]},
                      {"context_environment": "clientco-prod"})
    ]
    assert _ids(await store.query("compose port")) == {open_ku, *secret}

    as_guest()
    assert _ids(await store.query("compose port")) == {open_ku}
    for ku_id in secret:
        with pytest.raises(ToolError, match="not found"):
            await store.confirm(ku_id)
        with pytest.raises(ToolError, match="not found"):
            await store.flag(ku_id, reason="stale")
    assert (await store.confirm(open_ku))["ku"]["evidence"]["contributing_orgs"] == ["acme"]


async def test_duplicate_check_does_not_hand_a_hidden_ku_to_a_guest(store, as_guest):
    class SameVector:
        async def embed(self, _text):
            return [1.0] * 384

    store._embeddings = SameVector()
    as_guest(False)
    await store.propose(**{**KU, "summary": "compose", "detail": "at clientco"})
    as_guest()
    result = await store.propose(summary="compose", **KU)
    assert result["duplicate_of"] is None
    assert "clientco" not in str(result).lower()


@pytest.mark.parametrize("bad", [
    {"summary": "jane doe's build fails"},
    {"detail": "mail ops@internal.acme.io"},
    {"action": "costs 40 EUR a month"},
    {"action": "costs €40"},
    {"domains": ["clientco"]},
    {"context_pattern": "clientco"},
])
async def test_guest_proposal_with_private_content_is_refused(store, as_guest, bad):
    as_guest()
    with pytest.raises(ToolError, match="Not stored"):
        await store.propose(**{"summary": "x", **KU, **bad})
    assert (await store.status())["total"] == 0


async def test_a_refused_name_reaches_the_guest_but_not_the_usage_log(
    store, as_guest, monkeypatch, capsys
):
    monkeypatch.setattr("stolperfalle.store.store", store)
    as_guest()
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="Name found: 'clientco'"):
            await client.call_tool("propose", {"summary": "seen at ClientCo", **KU})
    err = capsys.readouterr().err
    assert '"error": "Not stored: the KU contains a customer or person name.' in err
    assert "clientco" not in err.lower()


async def test_guest_proposal_is_checked_after_base64_decoding(store, as_guest, monkeypatch):
    from stolperfalle.server import propose

    monkeypatch.setattr("stolperfalle.store.store", store)
    as_guest()
    enc = {k: base64.b64encode(v.encode()).decode()
           for k, v in {"summary": "at ClientCo", "detail": "d", "action": "a"}.items()}
    with pytest.raises(ToolError, match="Not stored"):
        await propose(**enc, domains=["x"], kind="pitfall", encoding="base64")


async def test_ordinary_commands_are_not_mistaken_for_private_content(store, as_guest):
    as_guest()
    result = await store.propose(**{**KU, "summary": "clone",
                                    "action": "git clone git@github.com:o/r.git; echo $1; npm i react@19.1.0"})
    assert result["ku"]["id"]


async def test_guest_miss_is_not_recorded(store, as_guest):
    def misses():
        return store._get_db().execute("SELECT COUNT(*) FROM query_misses").fetchone()[0]

    as_guest()
    await store.query("nothing matches this")
    assert misses() == 0
    as_guest(False)
    await store.query("nothing matches this")
    assert misses() == 1
