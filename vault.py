"""Saves gift cards to a 1Password vault and loads them back, using the 1Password CLI."""
import json
import os
import shutil
import subprocess
from datetime import date
from typing import Any

from wallet import Card, to_cents, dollars

VAULT_NAME = "Christmas Gift Cards"
TIMEOUT_SECONDS = 90  # long enough to approve the 1Password pop-up


class VaultError(Exception):
    """Safe to show: never contains card data."""


class OnePasswordVault:
    def __init__(self, name: str = VAULT_NAME):
        self.name = name
        self._op = shutil.which("op")

    def _run(self, *args: str, stdin: str | None = None) -> Any:
        if not self._op:
            raise VaultError("The 1Password CLI isn't installed.")
        # The CLI doesn't need our secrets, so it doesn't get them.
        env = {k: v for k, v in os.environ.items()
               if "_CARD_" not in k and k != "MCP_BEARER_TOKEN"}
        try:
            # Card data goes in through stdin: command lines are visible to other programs.
            done = subprocess.run(
                [self._op, *args, "--format", "json"], input=stdin if stdin is not None else "",
                capture_output=True, encoding="utf-8", timeout=TIMEOUT_SECONDS, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise VaultError("1Password didn't answer. Approve its pop-up, then try again.") from None
        if done.returncode != 0:
            raise VaultError("1Password refused. Check that it's unlocked, then try again.")
        try:
            return json.loads(done.stdout) if done.stdout.strip() else None
        except ValueError:
            raise VaultError("1Password sent back something unexpected.") from None

    def save(self, card: Card) -> str:
        """Store the card and return its 1Password item ID."""
        def f(id: str, label: str, value: str, type: str = "STRING") -> dict:
            return {"id": id, "type": type, "label": label, "value": value}
        item = {
            "title": f"{card.store} gift card",
            "category": "REWARD_PROGRAM",
            "fields": [
                f("company_name", "company name", card.store),
                f("giftcard_number", "card number", card.number, "CONCEALED"),
                f("pin", "PIN", card.pin, "CONCEALED"),
                f("giftcard_website", "store website", card.website),
                f("giftcard_balance", "balance", dollars(card.balance_cents)),
                f("giftcard_expiry", "expiry", card.expiry.isoformat()),
            ],
        }
        saved = self._run("item", "create", "--vault", self.name, "-", stdin=json.dumps(item))
        return saved["id"]

    def load(self) -> list[Card]:
        cards = []
        for row in self._run("item", "list", "--vault", self.name) or []:
            item = self._run("item", "get", row["id"], "--vault", self.name)
            v = {f.get("label"): f.get("value", "") for f in item.get("fields", [])}
            try:
                cards.append(Card(
                    v["company name"], v["store website"], to_cents(v["balance"]),
                    date.fromisoformat(v["expiry"]), v["card number"], v["PIN"], row["id"]))
            except (KeyError, ValueError, ArithmeticError):
                continue  # not one of our cards
        return cards

    def archive(self, item_id: str) -> None:
        """Moves the item to the 1Password archive, where it can be restored."""
        self._run("item", "delete", item_id, "--vault", self.name, "--archive")
