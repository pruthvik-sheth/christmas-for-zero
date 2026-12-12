"""Christmas for $0: the gift card MCP server.

Start it with: op run --environment <id> -- python server.py
"""
import asyncio
import hmac
import os
import threading
import time
from datetime import date
from decimal import Decimal
from typing import Annotated, Any

import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field

from guard import LeakGuard
from payments import Payments
from split import Person, find_best_split
from vault import OnePasswordVault, VaultError
from wallet import Wallet
from webapp import WEB_PORT, build_web_app

MCP_PORT = 8000
# Shorter than the tunnel's time limit. The bot can simply ask again.
WAIT_SECONDS = 45

Text = Annotated[str, Field(min_length=1, max_length=200)]
Price = Annotated[Decimal, Field(gt=0, le=10_000, decimal_places=2)]


def build_server(wallet: Wallet, guard: LeakGuard | None = None, payments: Payments | None = None,
                 wait_seconds: float = WAIT_SECONDS) -> MCPServer:
    guard = guard or LeakGuard(wallet.secrets())
    guard.protect_logs()
    payments = payments or Payments(wallet, lambda: guard.seen_by_ai)
    mcp = MCPServer(
        "christmas-for-zero",
        instructions=(
            "Turns forgotten gift cards into presents. Call list_cards first, find a few "
            "gift options per person at those stores, then call best_split. Fill the cart on the "
            "store's website and stop there: never check out or type card details. Then call "
            "pay_with_card once per gift. A human approves each payment on their own laptop. "
            "Card numbers and PINs are never available to you."
        ),
        middleware=[guard],
    )

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
    def list_cards() -> list[dict]:
        """List the gift cards: store, balance and expiry. Each card works only at its own store."""
        today = date.today()
        return [c.public(today) for c in wallet.cards]

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
    def best_split(people: list[Person]) -> dict[str, Any]:
        """Pick one gift per person so the buyer pays the least out of pocket.

        Send several gift options per person when you can, so there is a real choice.
        """
        try:
            payments.plan = find_best_split(wallet, people, date.today())
            return payments.plan
        except ValueError as e:
            raise ToolError(str(e)) from None

    # Tells the app this tool spends money, so it can show its own approval card too.
    @mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True))
    async def pay_with_card(person: Text, store: Text, item: Text, price: Price) -> dict[str, Any]:
        """Ask to pay for one gift with that store's gift card. This is a SIMULATED payment.

        A human must approve it on their laptop. You cannot approve it. If the status is
        "waiting", call this again with exactly the same details to keep waiting. If it is
        "declined", stop and ask the human what they want instead.
        """
        try:
            payment = payments.request(person, store, item, price)
        except ValueError as e:
            raise ToolError(str(e)) from None
        deadline = time.monotonic() + wait_seconds
        while payments.status(payment) == "waiting" and time.monotonic() < deadline:
            await asyncio.sleep(0.25)
        return payment.public()

    return mcp


class FrontDoor:
    """Checks the bearer token, and independently counts secrets in the bytes really sent."""

    def __init__(self, app: Any, token: str, guard: LeakGuard):
        self.app, self._token, self._guard = app, token.encode(), guard

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return
        sent = dict(scope["headers"]).get(b"authorization", b"")
        if not hmac.compare_digest(sent, b"Bearer " + self._token):
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"www-authenticate", b"Bearer")]})
            await send({"type": "http.response.body", "body": b"Unauthorized"})
            return
        tail = ""
        found: set[int] = set()

        async def counting_send(message: Any) -> None:
            nonlocal tail
            if message["type"] == "http.response.body":
                text = tail + message.get("body", b"").decode("utf-8", "replace")
                new = self._guard.find(text) - found
                found.update(new)
                self._guard.seen_by_ai += len(new)
                tail = text[-400:]  # catches a number split across two chunks
            await send(message)

        await self.app(scope, receive, counting_send)


def build_public_app(mcp: MCPServer, token: str, guard: LeakGuard, public_host: str = "") -> FrontDoor:
    # Only these addresses are answered. public_host is the Tailscale or tunnel name.
    hosts = [f"127.0.0.1:{MCP_PORT}", f"localhost:{MCP_PORT}"]
    if public_host:
        hosts += [public_host, f"{public_host}:443"]
    app = mcp.streamable_http_app(
        # No sessions, so Grok Bot stays connected when this server restarts.
        json_response=True, stateless_http=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=hosts,
            allowed_origins=[f"http://{h}" for h in hosts[:2]] + [f"https://{h}" for h in hosts[2:]],
        ),
    )
    return FrontDoor(app, token, guard)


def main() -> None:
    token = os.environ.get("MCP_BEARER_TOKEN", "")
    if len(token) < 32:
        raise SystemExit("MCP_BEARER_TOKEN is missing or too short. Check the 1Password Environment.")
    vault = OnePasswordVault()
    try:
        # The card that expires first comes first.
        wallet = Wallet(sorted(vault.load(), key=lambda c: c.expiry))
    except VaultError as e:
        raise SystemExit(f"Could not load cards from the '{vault.name}' vault. {e}")
    guard = LeakGuard(wallet.secrets() + [token])
    payments = Payments(wallet, lambda: guard.seen_by_ai)
    public_host = os.environ.get("PUBLIC_HOST", "")  # not a secret
    public = build_public_app(build_server(wallet, guard, payments), token, guard, public_host)

    web = uvicorn.Server(uvicorn.Config(
        build_web_app(wallet, payments, guard, vault), host="127.0.0.1", port=WEB_PORT, log_level="warning",
        proxy_headers=False))
    threading.Thread(target=web.run, daemon=True).start()
    for _ in range(50):
        if web.started:
            break
        time.sleep(0.1)
    else:
        raise SystemExit(f"The web app could not start. Is port {WEB_PORT} in use?")

    print(f"Web app (this laptop only): http://127.0.0.1:{WEB_PORT}", flush=True)
    print(f"MCP server (the tunnel points here): http://127.0.0.1:{MCP_PORT}/mcp", flush=True)
    uvicorn.run(public, host="127.0.0.1", port=MCP_PORT, log_level="info")


if __name__ == "__main__":
    main()
