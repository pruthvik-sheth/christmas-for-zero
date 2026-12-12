"""The web app: add gift cards and approve spending.

It runs on its own port, on this laptop only. Grok Bot and the tunnel can't reach it.
"""
import asyncio
import json
import re
import secrets
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from pydantic_core import to_json
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from guard import LeakGuard
from payments import Payment, Payments
from vault import OnePasswordVault, VaultError
from wallet import Card, Wallet, dollars, store_key, to_cents

WEB_PORT = 8001
WEB = Path(__file__).parent / "web"
FILES = {"style.css": "text/css", "app.js": "text/javascript", "landing.js": "text/javascript"}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


class BadCard(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


def _passes_real_card_check(number: str) -> bool:
    digits = [int(c) for c in reversed(number)]
    return sum(d if i % 2 == 0 else sum(divmod(2 * d, 10)) for i, d in enumerate(digits)) % 10 == 0


def read_card(form: dict) -> Card:
    """Turn the form into a Card. Error messages never repeat what was typed."""
    def text(name: str) -> str:
        value = form.get(name)
        return value.strip() if isinstance(value, str) else ""

    store = text("store")
    if not 1 <= len(store) <= 40:
        raise BadCard("store", "Enter the store's name, up to 40 characters.")
    website = store_key(text("website"))
    if len(website) > 80 or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}", website):
        raise BadCard("website", "Enter the store's website, like brooklinen.com.")
    try:
        balance = Decimal(text("balance").removeprefix("$"))
        if not (balance.is_finite() and 0 < balance <= 1000 and balance == round(balance, 2)):
            raise ValueError
    except (InvalidOperation, ValueError):
        raise BadCard("balance", "Enter a balance between $0.01 and $1,000.") from None
    try:
        expiry = date.fromisoformat(text("expiry"))
    except ValueError:
        raise BadCard("expiry", "Choose the expiry date.") from None
    if expiry < date.today():
        raise BadCard("expiry", "This card has already expired.")
    number = re.sub(r"[\s-]", "", text("number"))
    if not re.fullmatch(r"[0-9]{12,19}", number):
        raise BadCard("number", "Enter a card number with 12 to 19 digits.")
    if _passes_real_card_check(number):
        raise BadCard("number", "That could be a real card. Use a made-up number for this demo.")
    pin = re.sub(r"[\s-]", "", text("pin"))
    if not re.fullmatch(r"[0-9]{6,12}", pin):
        raise BadCard("pin", "Enter a PIN with 6 to 12 digits.")
    return Card(store, website, to_cents(balance), expiry, number, pin)


def build_web_app(wallet: Wallet, payments: Payments, guard: LeakGuard, vault: OnePasswordVault,
                  port: int = WEB_PORT) -> Starlette:
    # Only our own page knows this key, so another website can't act for you.
    app_key = secrets.token_urlsafe(32)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    saving = asyncio.Lock()

    def refused(request: Request) -> Response | None:
        """Refuse anything that isn't this laptop's own browser, tunnels included."""
        through_proxy = any(
            h.startswith(("cf-", "x-forwarded-", "tailscale-")) or h == "forwarded"
            for h in request.headers)
        if request.headers.get("host") not in hosts or through_proxy:
            return JSONResponse({"error": "This app only opens on the laptop."}, 403, HEADERS)
        return None

    def wrong_key(request: Request) -> Response | None:
        sent = request.headers.get("x-app-key", "")
        if not secrets.compare_digest(sent.encode(), app_key.encode()):
            return JSONResponse({"error": "Reload the page and try again."}, 403, HEADERS)
        return None

    async def body(request: Request) -> dict:
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > 10_000:
                return {}
        try:
            data = json.loads(raw)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def page(name: str):
        async def show(request: Request) -> Response:
            if no := refused(request):
                return no
            html = (WEB / name).read_text(encoding="utf-8")
            html = html.replace("__ICONS__", (WEB / "icons.svg").read_text(encoding="utf-8"))
            html = html.replace("__APP_KEY__", app_key)
            return HTMLResponse(html, headers=HEADERS)
        return show

    async def asset(request: Request) -> Response:
        if no := refused(request):
            return no
        name = request.path_params["name"]
        if name not in FILES:
            return JSONResponse({"error": "Not found"}, 404, HEADERS)
        return FileResponse(WEB / name, media_type=FILES[name], headers=HEADERS)

    def show_payment(p: Payment) -> dict:
        return {**p.public(), "time": p.finished_at}

    async def state(request: Request) -> Response:
        if no := refused(request):
            return no
        today = date.today()
        waiting, finished = payments.waiting(), payments.finished()
        paid = [p for p in finished if p.status == "paid"]
        total = sum(p.price_cents for p in paid)
        covered = sum(p.card_pays_cents for p in paid)
        return JSONResponse({
            "cards": [c.public(today) for c in wallet.cards],
            "waiting": [show_payment(p) for p in waiting],
            "finished": [show_payment(p) for p in reversed(finished)],
            "plan": payments.plan,
            "totals": {"gifts": len(paid), "total": dollars(total), "cards_paid": dollars(covered),
                       "you_paid": dollars(total - covered)},
            "seen_by_ai": guard.seen_by_ai,
            "replies_checked": guard.replies_checked,
        }, headers=HEADERS)

    async def add_card(request: Request) -> Response:
        if no := refused(request) or wrong_key(request):
            return no
        try:
            card = read_card(await body(request))
        except BadCard as e:
            return JSONResponse({"error": str(e), "field": e.field}, 422, HEADERS)
        async with saving:
            if wallet.find(card.website) or wallet.find(card.store):
                return JSONResponse({"error": "You already have a gift card for that store.",
                                     "field": "store"}, 409, HEADERS)
            # A PIN that looks like a date or balance would make the guard block normal replies.
            normal = to_json([c.public(date.today()) for c in [*wallet.cards, card]]).decode()
            if LeakGuard([card.number, card.pin]).contains_secret(normal):
                return JSONResponse({"error": "Choose a PIN that isn't a date.", "field": "pin"},
                                    422, HEADERS)
            # Protected before anything else can happen to it.
            guard.protect([card.number, card.pin])
            try:
                card.item_id = await asyncio.to_thread(vault.save, card)
            except VaultError as e:
                return JSONResponse({"error": str(e)}, 502, HEADERS)
            wallet.add(card)
        return JSONResponse({"saved": card.store}, 201, HEADERS)

    async def remove_card(request: Request) -> Response:
        if no := refused(request) or wrong_key(request):
            return no
        website = (await body(request)).get("website")
        async with saving:
            card = next((c for c in wallet.cards if c.website == website), None)
            if card is None:
                return JSONResponse({"error": "That card is already gone."}, 404, HEADERS)
            try:
                payments.remove_card(card)
            except ValueError as e:
                return JSONResponse({"error": str(e)}, 409, HEADERS)
            if card.item_id:
                try:
                    await asyncio.to_thread(vault.archive, card.item_id)
                except VaultError as e:
                    wallet.add(card)
                    return JSONResponse({"error": str(e)}, 502, HEADERS)
        return JSONResponse({"removed": card.store}, headers=HEADERS)

    async def decide(request: Request) -> Response:
        if no := refused(request) or wrong_key(request):
            return no
        data = await body(request)
        if data.get("answer") not in ("approve", "decline"):
            return JSONResponse({"error": "Choose approve or decline."}, 400, HEADERS)
        p = payments.decide(str(data.get("payment_id")), approve=data["answer"] == "approve")
        if p is None:
            return JSONResponse({"error": "This request is already finished."}, 409, HEADERS)
        return JSONResponse(show_payment(p), headers=HEADERS)

    return Starlette(routes=[
        Route("/", page("landing.html")),
        Route("/wallet", page("wallet.html")),
        Route("/web/{name}", asset),
        Route("/api/state", state),
        Route("/api/cards", add_card, methods=["POST"]),
        Route("/api/cards/remove", remove_card, methods=["POST"]),
        Route("/api/decide", decide, methods=["POST"]),
    ])
