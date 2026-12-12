"""The gift cards. Card numbers and PINs stay inside this file's objects."""
import os
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

# Not secret: store, starting balance (in cents) and expiry date.
DEMO_CARDS = [
    # env prefix, store name, website, balance, expiry
    ("DEATHWISH", "Death Wish Coffee", "deathwishcoffee.com", 3500, date(2027, 1, 15)),
    ("BROOKLINEN", "Brooklinen", "brooklinen.com", 2500, date(2026, 12, 31)),
    ("COLOURPOP", "ColourPop", "colourpop.com", 1000, date(2027, 3, 31)),
]


def dollars(cents: int) -> str:
    return f"{cents / 100:.2f}"


def to_cents(amount: str | Decimal) -> int:
    return int(Decimal(amount) * 100)


def store_key(text: str) -> str:
    """'https://www.Brooklinen.com/products/x' -> 'brooklinen.com'."""
    text = re.sub(r"^https?://", "", text.strip().lower()).split("/")[0]
    return re.sub(r"\s+", "", text.removeprefix("www."))


@dataclass
class Card:
    store: str
    website: str
    balance_cents: int
    expiry: date
    # repr=False: printing a Card can never show these.
    number: str = field(repr=False)
    pin: str = field(repr=False)
    item_id: str = ""  # its 1Password item, when added in the web app

    def usable(self, today: date) -> bool:
        return self.balance_cents > 0 and self.expiry >= today

    def public(self, today: date) -> dict:
        """The only view of a card that ever leaves the server."""
        return {
            "store": self.store,
            "website": self.website,
            "balance": dollars(self.balance_cents),
            "expiry": self.expiry.isoformat(),
            "days_left": (self.expiry - today).days,
        }


class Wallet:
    def __init__(self, cards: list[Card]):
        self.cards = cards
        # Shared with Payments, so a card can't change halfway through a payment.
        self.lock = threading.RLock()

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Wallet":
        names = [f"{c[0]}_CARD_{part}" for c in DEMO_CARDS for part in ("NUMBER", "PIN")]
        missing = [n for n in names if not env.get(n)]
        if missing:
            raise RuntimeError(
                "Missing secrets: " + ", ".join(missing)
                + ". Start with: op run --environment <id> -- python server.py"
            )
        return cls([
            Card(store, site, cents, expiry, env[f"{p}_CARD_NUMBER"], env[f"{p}_CARD_PIN"])
            for p, store, site, cents, expiry in DEMO_CARDS
        ])

    def find(self, store: str) -> Card | None:
        """Exact store name or website only, so a card never matches another store."""
        key = store_key(store)
        return next(
            (c for c in self.cards if key in (store_key(c.store), c.website)), None
        )

    def add(self, card: Card) -> None:
        with self.lock:
            if self.find(card.website) or self.find(card.store):
                raise ValueError("You already have a gift card for that store.")
            self.cards.append(card)

    def secrets(self) -> list[str]:
        return [s for c in self.cards for s in (c.number, c.pin)]
