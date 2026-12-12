import asyncio
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

import httpx2
import pytest
from mcp import Client

sys.path.insert(0, str(Path(__file__).parent))
from test_tools import ENV, assert_clean, restore_logging  # noqa: F401
import payments as payments_module
from guard import LeakGuard
from payments import Payments
from server import build_public_app, build_server
from vault import VaultError
from wallet import Wallet
from webapp import build_web_app

TOKEN = "t" * 48
DAD = {"person": "Dad", "store": "deathwishcoffee.com", "item": "Coffee", "price": 35}
SISTER = {"person": "Sister", "store": "colourpop.com", "item": "Palette", "price": 12}


class FakeVault:
    """Stands in for 1Password."""
    def __init__(self):
        self.saved, self.archived, self.fail = [], [], False

    def save(self, card):
        if self.fail:
            raise VaultError("1Password refused.")
        self.saved.append(card)
        return f"item-{len(self.saved)}"

    def archive(self, item_id):
        if self.fail:
            raise VaultError("1Password refused.")
        self.archived.append(item_id)


class Setup:
    def __init__(self, folder):
        self.wallet = Wallet.from_env(ENV)
        self.guard = LeakGuard(self.wallet.secrets() + [TOKEN])
        self.audit_file = folder / "audit.jsonl"
        self.payments = Payments(self.wallet, lambda: self.guard.seen_by_ai, self.audit_file)
        self.mcp = build_server(self.wallet, self.guard, self.payments, wait_seconds=0.3)
        self.vault = FakeVault()
        self.page = build_web_app(self.wallet, self.payments, self.guard, self.vault)

    def pay(self, args):
        async def go():
            async with Client(self.mcp) as c:
                return await c.call_tool("pay_with_card", args)
        return asyncio.run(go())

    def browser(self, method, path, base="http://127.0.0.1:8001", **kw):
        return request(self.page, method, base + path, **kw)

    def key(self):
        return re.search(r'name="app-key" content="([^"]+)"', self.browser("GET", "/wallet").text)[1]

    def post(self, path, data):
        return self.browser("POST", path, json=data, headers={"X-App-Key": self.key()})

    def click(self, answer, payment_id):
        return self.post("/api/decide", dict(payment_id=payment_id, answer=answer))

    def audit(self):
        return [json.loads(x) for x in self.audit_file.read_text().splitlines()]

    def balance(self, store):
        return self.wallet.find(store).balance_cents


def request(app, method, url, **kw):
    async def go():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as c:
            return await c.request(method, url, **kw)
    return asyncio.run(go())


@pytest.fixture
def s(tmp_path):
    return Setup(tmp_path)


def test_nothing_is_paid_until_a_human_approves(s):
    r = s.pay(DAD).structured_content
    assert r["status"] == "waiting" and s.balance("deathwishcoffee.com") == 3500
    assert s.click("approve", r["payment_id"]).status_code == 200
    assert s.balance("deathwishcoffee.com") == 0
    assert s.pay(DAD).structured_content["status"] == "paid"


def test_tool_call_finishes_when_human_clicks_while_it_waits(s):
    s.mcp = build_server(s.wallet, s.guard, s.payments, wait_seconds=10)

    async def go():
        async with Client(s.mcp) as c:
            call = asyncio.create_task(c.call_tool("pay_with_card", SISTER))
            while not s.payments.waiting():
                await asyncio.sleep(0.02)
            s.payments.decide(s.payments.waiting()[0].id, approve=True)
            return await asyncio.wait_for(call, 5)
    r = asyncio.run(go()).structured_content
    assert (r["status"], r["gift_card_pays"], r["you_pay"]) == ("paid", "10.00", "2.00")


def test_asking_again_never_pays_twice(s):
    first = s.pay(DAD).structured_content["payment_id"]
    assert s.pay(DAD).structured_content["payment_id"] == first
    s.click("approve", first)
    s.click("approve", first)
    s.pay(DAD)
    assert [a["event"] for a in s.audit()] == ["requested", "paid"]


def test_decline_is_final(s):
    pid = s.pay(DAD).structured_content["payment_id"]
    s.click("decline", pid)
    s.click("approve", pid)
    assert s.pay(DAD).structured_content["status"] == "declined"
    assert s.balance("deathwishcoffee.com") == 3500


def test_two_approvals_cannot_overspend_a_card(s):
    a = s.pay({**DAD, "person": "Mom", "store": "brooklinen.com", "price": 20}).structured_content
    b = s.pay({**DAD, "person": "Aunt", "store": "brooklinen.com", "price": 20}).structured_content
    s.click("approve", a["payment_id"])
    s.click("approve", b["payment_id"])
    assert s.balance("brooklinen.com") == 500
    assert s.audit()[-1]["event"] == "failed"


def test_old_requests_expire(s, monkeypatch):
    pid = s.pay(DAD).structured_content["payment_id"]
    monkeypatch.setattr(payments_module, "APPROVAL_MINUTES", -1)
    s.click("approve", pid)
    assert s.balance("deathwishcoffee.com") == 3500 and s.audit()[-1]["event"] == "expired"


def test_if_audit_cannot_be_saved_nothing_is_paid(s, tmp_path):
    p = s.payments.request("Dad", "deathwishcoffee.com", "Coffee", Decimal(35))
    s.payments._audit_file = tmp_path / "missing" / "audit.jsonl"
    with pytest.raises(OSError):
        s.payments.decide(p.id, approve=True)
    assert s.balance("deathwishcoffee.com") == 3500 and p.status == "waiting"


# --- the bot cannot approve itself ---

def test_bot_has_no_approve_tool_and_extra_arguments_do_nothing(s):
    async def names():
        async with Client(s.mcp) as c:
            return {t.name for t in (await c.list_tools()).tools}
    assert asyncio.run(names()) == {"list_cards", "best_split", "pay_with_card"}
    s.pay({**DAD, "approved": True, "status": "paid", "approval": "human"})
    assert s.balance("deathwishcoffee.com") == 3500


def test_public_server_has_no_approval_page(s):
    app = build_public_app(s.mcp, TOKEN, s.guard)
    pid = s.payments.request("Dad", "deathwishcoffee.com", "Coffee", Decimal(35)).id
    h = {"Authorization": f"Bearer {TOKEN}"}
    assert request(app, "GET", "http://127.0.0.1:8000/", headers=h).status_code == 404
    r = request(app, "POST", "http://127.0.0.1:8000/api/decide", headers=h,
                json=dict(payment_id=pid, answer="approve"))
    assert r.status_code == 404 and s.balance("deathwishcoffee.com") == 3500


@pytest.mark.parametrize("base,headers", [
    ("https://something.trycloudflare.com", {}),
    ("http://evil.example:8001", {}),
    ("http://127.0.0.1:8001", {"CF-Connecting-IP": "1.2.3.4"}),
    ("http://127.0.0.1:8001", {"X-Forwarded-For": "1.2.3.4"}),
    ("http://127.0.0.1:8001", {"Tailscale-User-Login": "someone"}),
])
def test_approval_page_refuses_tunnels_and_other_hosts(s, base, headers):
    for method, path in (("GET", "/"), ("GET", "/wallet"), ("GET", "/api/state"), ("POST", "/api/decide")):
        assert s.browser(method, path, base=base, headers=headers).status_code == 403


def test_another_website_cannot_submit_the_form(s):
    pid = s.pay(DAD).structured_content["payment_id"]
    for key in ("", "wrong"):
        r = s.browser("POST", "/api/decide", json=dict(payment_id=pid, answer="approve"), headers={"X-App-Key": key})
        assert r.status_code == 403
    assert s.browser("GET", f"/api/decide?payment_id={pid}&answer=approve").status_code == 405
    assert s.balance("deathwishcoffee.com") == 3500


# --- bearer token, leaks and audit log ---

@pytest.mark.parametrize("header", [None, "", "Bearer ", "Bearer wrong", TOKEN])
def test_wrong_token_is_refused(s, header):
    app = build_public_app(s.mcp, TOKEN, s.guard)
    h = {} if header is None else {"Authorization": header}
    assert request(app, "POST", "http://127.0.0.1:8000/mcp", headers=h).status_code == 401


def test_seen_by_ai_counter_really_counts(s):
    """Skip the guard and leak on purpose, split over two chunks. The counter must notice."""
    number = s.wallet.cards[0].number.encode()

    async def leaky(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"x" + number[:9], "more_body": True})
        await send({"type": "http.response.body", "body": number[9:]})
    from server import FrontDoor
    request(FrontDoor(leaky, TOKEN, s.guard), "GET", "http://x/", headers={"Authorization": f"Bearer {TOKEN}"})
    assert s.guard.seen_by_ai >= 1


def test_payment_audit_and_page_are_clean(s, caplog, capsys):
    caplog.set_level("DEBUG")
    r = s.pay(SISTER)
    waiting_page = s.browser("GET", "/wallet").text + s.browser("GET", "/api/state").text
    s.click("approve", r.structured_content["payment_id"])
    out = capsys.readouterr()
    assert_clean(r.model_dump_json() + waiting_page + s.browser("GET", "/api/state").text
                 + s.audit_file.read_text() + caplog.text + out.out + out.err)
    paid = s.audit()[-1]
    assert paid["card_used"] == "ColourPop gift card" and paid["amount"] == "10.00"
    assert "approved by human" in paid["approval"] and paid["time"]
    assert paid["card_numbers_seen_by_ai"] == 0 and paid["simulated"] is True


def test_wrong_store_gives_a_helpful_error(s):
    r = s.pay({**DAD, "store": "allbirds.com"})
    assert r.is_error and "No gift card works" in r.content[0].text


@pytest.mark.parametrize("host,ok", [
    ("elf.example.ts.net", True), ("127.0.0.1:8000", True), ("evil.example", False)])
def test_only_known_addresses_are_answered(s, host, ok):
    app = build_public_app(s.mcp, TOKEN, s.guard, public_host="elf.example.ts.net")
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}

    async def go():
        async with app.app.router.lifespan_context(app.app):
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as c:
                return await c.post(f"http://{host}/mcp", json=body, headers={
                    "Authorization": f"Bearer {TOKEN}", "Accept": "application/json, text/event-stream"})
    assert asyncio.run(go()).status_code == (200 if ok else 421)
