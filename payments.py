"""Simulated gift card payments. Only a human on this laptop can approve one."""
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from wallet import Card, Wallet, dollars

APPROVAL_MINUTES = 15
MAX_WAITING = 10


@dataclass
class Payment:
    person: str
    item: str
    card: Card = field(repr=False)
    price_cents: int = 0
    card_pays_cents: int = 0
    status: str = "waiting"  # waiting, paid, declined, expired or failed
    id: str = field(default_factory=lambda: "pay_" + secrets.token_hex(4))
    asked_at: float = field(default_factory=time.monotonic)
    finished_at: str = ""

    def public(self) -> dict:
        """What Grok Bot sees."""
        return {
            "payment_id": self.id,
            "status": self.status,
            "person": self.person,
            "item": self.item,
            "store": self.card.store,
            "price": dollars(self.price_cents),
            "gift_card_pays": dollars(self.card_pays_cents),
            "you_pay": dollars(self.price_cents - self.card_pays_cents),
            "simulated": True,
        }


class Payments:
    def __init__(self, wallet: Wallet, seen_by_ai: Callable[[], int],
                 audit_file: Path = Path(__file__).parent / "audit.jsonl"):
        self._wallet = wallet
        self._seen_by_ai = seen_by_ai
        self._audit_file = audit_file
        self._lock = wallet.lock
        self._payments: list[Payment] = []
        self.plan: dict | None = None  # Grok Bot's latest gift plan

    def request(self, person: str, store: str, item: str, price: Decimal) -> Payment:
        """Ask for a payment. Moves no money. Asking again returns the same request."""
        cents = int(price * 100)
        with self._lock:
            self._expire_old()
            card = self._wallet.find(store)
            if card is None:
                raise ValueError("No gift card works at that store.")
            for p in self._payments:
                if (p.person, p.item, p.card, p.price_cents) == (person, item, card, cents) \
                        and p.status in ("waiting", "paid", "declined"):
                    return p
            if not card.usable(date.today()):
                raise ValueError("That gift card is empty or expired.")
            if sum(p.status == "waiting" for p in self._payments) >= MAX_WAITING:
                raise ValueError("Too many payments are already waiting for approval.")
            p = Payment(person, item, card, cents, min(cents, card.balance_cents))
            self._audit("requested", p, approval="waiting")
            self._payments.append(p)
            return p

    def decide(self, payment_id: str, approve: bool) -> Payment | None:
        """Called only by the approval page, never by an MCP tool."""
        with self._lock:
            self._expire_old()
            p = next((x for x in self._payments if x.id == payment_id), None)
            if p is None or p.status != "waiting":
                return None
            if not approve:
                self._audit("declined", p, approval="declined by human on approval page")
                p.status = "declined"
            elif not p.card.usable(date.today()) or p.card not in self._wallet.cards \
                    or p.card.balance_cents < p.card_pays_cents:
                self._audit("failed", p, approval="approved, but the card balance had changed")
                p.status = "failed"
            else:
                # Written first: if the audit log can't be saved, nothing is paid.
                self._audit("paid", p, approval="approved by human on approval page")
                p.card.balance_cents -= p.card_pays_cents
                p.status = "paid"
            p.finished_at = datetime.now().strftime("%I:%M %p").lstrip("0")
            return p

    def status(self, p: Payment) -> str:
        with self._lock:
            self._expire_old()
            return p.status

    def waiting(self) -> list[Payment]:
        with self._lock:
            self._expire_old()
            return [p for p in self._payments if p.status == "waiting"]

    def finished(self) -> list[Payment]:
        with self._lock:
            return [p for p in self._payments if p.status != "waiting"]

    def remove_card(self, card: Card) -> None:
        with self._lock:
            self._expire_old()
            if any(p.status == "waiting" and p.card is card for p in self._payments):
                raise ValueError("Answer the waiting payment for this card first.")
            self._wallet.cards.remove(card)

    def seen_by_ai(self) -> int:
        return self._seen_by_ai()

    def _expire_old(self) -> None:
        for p in self._payments:
            if p.status == "waiting" and time.monotonic() - p.asked_at > APPROVAL_MINUTES * 60:
                self._audit("expired", p, approval="nobody answered in time")
                p.status = "expired"

    def _audit(self, event: str, p: Payment, approval: str) -> None:
        line = {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "event": event,
            "payment_id": p.id,
            "card_used": f"{p.card.store} gift card",
            "amount": dollars(p.card_pays_cents),
            "person": p.person,
            "item": p.item,
            "approval": approval,
            "simulated": True,
            "card_numbers_seen_by_ai": self._seen_by_ai(),
        }
        with self._audit_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
