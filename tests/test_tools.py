import asyncio
import json
import logging
import random
import sys
from datetime import date
from itertools import product
from pathlib import Path

import pytest
from mcp import Client, MCPError

sys.path.insert(0, str(Path(__file__).parent.parent))
from server import build_server
from split import Person, find_best_split
from wallet import DEMO_CARDS, Wallet

TODAY = date(2026, 12, 12)
# Made-up values used only in tests. The real demo values live in 1Password.
ENV = {
    f"{c[0]}_CARD_{part}": str(i) * n
    for i, c in enumerate(DEMO_CARDS, 4)
    for part, n in (("NUMBER", 16), ("PIN", 8))
}


@pytest.fixture(autouse=True)
def restore_logging():
    factory = logging.getLogRecordFactory()
    yield
    logging.setLogRecordFactory(factory)


@pytest.fixture
def wallet():
    return Wallet.from_env(ENV)


def person(name, *options):
    return Person(person=name, options=[dict(store=s, item=i, price=p) for s, i, p in options])


DEMO = [
    person("Dad", ("deathwishcoffee.com", "Coffee", "35.00")),
    person("Mom", ("brooklinen.com", "Pillowcase", "22.25")),
    person("Sister", ("colourpop.com", "Palette", "12.00")),
]


def call(server, tool, args=None):
    async def go():
        async with Client(server) as c:
            try:
                return await c.call_tool(tool, args or {})
            except MCPError as e:
                return e
    result = asyncio.run(go())
    if isinstance(result, MCPError):
        raise result
    return result


def assert_clean(text):
    squashed = text.replace(" ", "").replace("-", "")
    for secret in ENV.values():
        assert secret not in squashed


# --- best_split ---

def test_demo_numbers(wallet):
    r = find_best_split(wallet, DEMO, TODAY)
    assert (r["total"], r["gift_cards_pay"], r["you_pay"]) == ("69.25", "67.25", "2.00")
    assert [g["you_pay"] for g in r["plan"]] == ["0.00", "0.00", "2.00"]
    assert r["left_on_cards"]["Brooklinen"] == "2.75"


def test_picks_the_option_the_card_covers(wallet):
    r = find_best_split(wallet, [person(
        "Mom", ("allbirds.com", "Socks", 15), ("www.brooklinen.com", "Pillowcase", 22.25))], TODAY)
    assert r["plan"][0]["store"] == "Brooklinen" and r["you_pay"] == "0.00"


def test_one_card_is_not_spent_twice(wallet):
    r = find_best_split(wallet, [
        person("Mom", ("brooklinen.com", "A", 20)), person("Aunt", ("Brooklinen", "B", 20))], TODAY)
    assert r["you_pay"] == "15.00"


def test_expired_card_is_not_used(wallet):
    assert find_best_split(wallet, DEMO, date(2027, 1, 1))["you_pay"] == "24.25"


def test_card_never_matches_another_store(wallet):
    for store in ("notbrooklinen.com", "brooklinen.com.evil.com", "allbirds.com", ""):
        assert wallet.find(store) is None


def test_matches_independent_brute_force(wallet):
    rng = random.Random(1)
    balances = {"deathwishcoffee.com": 3500, "brooklinen.com": 2500, "colourpop.com": 1000, "allbirds.com": 0}
    for _ in range(150):
        raw = [[(rng.choice(list(balances)), rng.randint(100, 5000)) for _ in range(rng.randint(1, 4))]
               for _ in range(rng.randint(1, 4))]
        expected = min(
            sum(max(0, sum(c for s, c in combo if s == store) - bal) for store, bal in balances.items())
            for combo in product(*raw))
        people = [person(str(i), *[(s, "x", f"{c / 100:.2f}") for s, c in o]) for i, o in enumerate(raw)]
        assert find_best_split(wallet, people, TODAY)["you_pay"] == f"{expected / 100:.2f}"


@pytest.mark.parametrize("price", [-5, 0, "1.999", "NaN"])
def test_bad_prices_are_rejected(price):
    with pytest.raises(ValueError):
        person("Dad", ("brooklinen.com", "x", price))


# --- no card number leaks ---

def test_list_cards_has_only_safe_fields(wallet):
    r = call(build_server(wallet), "list_cards")
    assert not r.is_error
    assert_clean(r.model_dump_json())
    cards = r.structured_content["result"]
    assert len(cards) == 3
    for c in cards:
        assert set(c) == {"store", "website", "balance", "expiry", "days_left"}


def test_best_split_through_mcp_is_clean(wallet):
    r = call(build_server(wallet), "best_split", {"people": [p.model_dump(mode="json") for p in DEMO]})
    assert not r.is_error and json.loads(r.content[0].text)["total"] == "69.25"
    assert_clean(r.model_dump_json())


def test_printing_and_logging_cards_is_clean(wallet, capsys, caplog):
    caplog.set_level("DEBUG")
    server = build_server(wallet)
    print(wallet.cards, wallet.cards[0])
    call(server, "list_cards")
    out = capsys.readouterr()
    assert_clean(out.out + out.err + caplog.text)


def test_missing_secret_error_names_variable_only():
    env = {**ENV, "COLOURPOP_CARD_PIN": ""}
    with pytest.raises(RuntimeError) as e:
        Wallet.from_env(env)
    assert "COLOURPOP_CARD_PIN" in str(e.value)
    assert_clean(str(e.value))


@pytest.mark.parametrize("style", ["plain", "spaced"])
def test_guard_blocks_a_buggy_tool(wallet, style):
    """Plant a tool that leaks on purpose: the guard must stop it."""
    server = build_server(wallet)
    number = wallet.cards[0].number

    @server.tool()
    def buggy() -> str:
        return number if style == "plain" else " ".join(number[i:i + 4] for i in range(0, 16, 4))

    with pytest.raises(MCPError) as e:
        call(server, "buggy")
    assert "Blocked" in str(e.value)
    assert_clean(str(e.value))
    assert server.middleware[-1].leaks_blocked == 1


def test_crashing_tool_leaks_nothing_to_ai_or_logs(wallet, caplog, capsys):
    caplog.set_level("DEBUG")
    server = build_server(wallet)

    @server.tool()
    def crash() -> str:
        raise ValueError(f"declined {wallet.cards[0].number}")

    r = call(server, "crash")
    assert r.is_error
    assert_clean(r.model_dump_json())
    out = capsys.readouterr()
    assert_clean(caplog.text + out.out + out.err)
    assert server.middleware[-1].logs_redacted >= 1
