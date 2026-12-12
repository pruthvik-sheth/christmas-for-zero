import json
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_payments import DAD, FakeVault, Setup, restore_logging, s  # noqa: F401
from test_tools import assert_clean
from vault import OnePasswordVault, VaultError
from wallet import Card

NUMBER, PIN = "9123456789012345", "91827364"
CARD = {
    "store": "Allbirds", "website": "https://www.allbirds.com/", "balance": "$40",
    "expiry": (date.today() + timedelta(days=90)).isoformat(),
    "number": "9123 4567 8901 2345", "pin": PIN,
}


def clean(text):
    squashed = text.replace(" ", "").replace("-", "")
    assert NUMBER not in squashed and PIN not in squashed


def list_cards(setup):
    import asyncio
    from mcp import Client

    async def go():
        async with Client(setup.mcp) as c:
            return await c.call_tool("list_cards", {})
    return asyncio.run(go())


def test_new_card_goes_to_1password_then_grok_bot_sees_only_safe_fields(s):
    r = s.post("/api/cards", CARD)
    assert r.status_code == 201 and r.json() == {"saved": "Allbirds"}
    assert [c.number for c in s.vault.saved] == [NUMBER]
    seen = list_cards(s)
    new = seen.structured_content["result"][-1]
    assert (new["store"], new["website"], new["balance"]) == ("Allbirds", "allbirds.com", "40.00")
    assert set(new) == {"store", "website", "balance", "expiry", "days_left"}
    clean(r.text + seen.model_dump_json() + s.browser("GET", "/api/state").text)
    # The guard now knows the new number as well.
    assert s.guard.contains_secret(f"oops {NUMBER}") and s.guard.contains_secret(PIN)


def test_new_card_can_be_spent(s):
    s.post("/api/cards", CARD)
    pid = s.pay({**DAD, "store": "allbirds.com", "price": 30}).structured_content["payment_id"]
    s.click("approve", pid)
    assert s.balance("Allbirds") == 1000


def test_if_1password_fails_the_card_is_not_added(s):
    s.vault.fail = True
    r = s.post("/api/cards", CARD)
    assert r.status_code == 502 and s.wallet.find("Allbirds") is None
    clean(r.text)


@pytest.mark.parametrize("field,value", [
    ("store", ""), ("store", "x" * 41), ("website", "not a website"), ("website", "javascript:alert(1)"),
    ("balance", "0"), ("balance", "-5"), ("balance", "NaN"), ("balance", "1e9"), ("balance", "1.999"),
    ("expiry", "soon"), ("expiry", "2020-01-01"), ("number", "123"), ("number", "abcd" * 4),
    ("number", "4111111111111111"), ("pin", "1234"), ("pin", None), ("number", 9123456789012345)])
def test_bad_cards_are_refused_and_never_repeated_back(s, field, value):
    r = s.post("/api/cards", {**CARD, field: value})
    assert r.status_code == 422 and r.json()["field"] == field
    assert not s.vault.saved
    if isinstance(value, str) and len(value) > 8:
        assert value not in r.text
    clean(r.text)


def test_pin_that_matches_a_visible_date_is_refused(s):
    r = s.post("/api/cards", {**CARD, "pin": CARD["expiry"].replace("-", "")})
    assert r.status_code == 422 and r.json()["field"] == "pin"
    assert not list_cards(s).is_error


def test_one_card_per_store(s):
    assert s.post("/api/cards", {**CARD, "store": "Other", "website": "brooklinen.com"}).status_code == 409
    assert not s.vault.saved


def test_remove_archives_in_1password(s):
    s.post("/api/cards", CARD)
    assert s.post("/api/cards/remove", {"website": "allbirds.com"}).status_code == 200
    assert s.vault.archived == ["item-1"] and s.wallet.find("Allbirds") is None
    s.post("/api/cards", CARD)
    s.vault.fail = True
    assert s.post("/api/cards/remove", {"website": "allbirds.com"}).status_code == 502
    assert s.wallet.find("Allbirds") is not None


def test_cannot_remove_a_card_with_a_waiting_payment(s):
    s.pay(DAD)
    assert s.post("/api/cards/remove", {"website": "deathwishcoffee.com"}).status_code == 409


def test_another_website_cannot_add_or_remove_cards(s):
    for path, data in (("/api/cards", CARD), ("/api/cards/remove", {"website": "brooklinen.com"})):
        for headers in ({}, {"X-App-Key": "wrong"}):
            assert s.browser("POST", path, json=data, headers=headers).status_code == 403
        assert s.browser("POST", path, base="https://x.trycloudflare.com", json=data,
                         headers={"X-App-Key": s.key()}).status_code == 403
    assert len(s.wallet.cards) == 3 and not s.vault.saved


def test_pages_and_assets(s):
    for path in ("/", "/wallet", "/web/style.css", "/web/app.js"):
        r = s.browser("GET", path)
        assert r.status_code == 200 and "default-src 'none'" in r.headers["content-security-policy"]
        assert "__ICONS__" not in r.text and "__APP_KEY__" not in r.text
        assert_clean(r.text)
    for path in ("/web/wallet.html", "/web/..%2fserver.py", "/web/..%2fimport-me.env"):
        assert s.browser("GET", path).status_code == 404
    # Grok Bot's text is only ever inserted as text.
    script = s.browser("GET", "/web/app.js").text
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script


# --- the 1Password CLI wrapper ---

def a_card():
    return Card("Allbirds", "allbirds.com", 4000, date(2027, 3, 1), NUMBER, PIN)


def test_secrets_reach_the_cli_through_stdin_only(monkeypatch):
    monkeypatch.setenv("MCP_BEARER_TOKEN", "token")
    monkeypatch.setenv("COLOURPOP_CARD_PIN", "pin")
    seen = {}

    def fake_run(command, **kw):
        seen.update(kw, command=command)
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"id": "abc"}), stderr="")
    monkeypatch.setattr(subprocess, "run", fake_run)
    v = OnePasswordVault()
    v._op = "op"
    assert v.save(a_card()) == "abc"
    clean(" ".join(seen["command"]))
    assert NUMBER in seen["input"] and PIN in seen["input"]
    assert "MCP_BEARER_TOKEN" not in seen["env"] and "COLOURPOP_CARD_PIN" not in seen["env"]


def test_cli_errors_never_repeat_card_data(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda c, **kw: subprocess.CompletedProcess(
        c, 1, stdout=NUMBER, stderr=f"bad item {NUMBER}"))
    v = OnePasswordVault()
    v._op = "op"
    with pytest.raises(VaultError) as e:
        v.save(a_card())
    clean(str(e.value))
