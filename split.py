"""Finds the cheapest way to buy one gift per person using the gift cards."""
from datetime import date
from decimal import Decimal
from itertools import product
from math import prod
from typing import Annotated

from pydantic import BaseModel, Field

from wallet import Wallet, dollars

MAX_COMBINATIONS = 200_000


class GiftOption(BaseModel):
    store: str = Field(description="Store name or website, e.g. brooklinen.com")
    item: str = Field(description="Product name")
    price: Annotated[Decimal, Field(gt=0, le=10_000, decimal_places=2)] = Field(
        description="Price in US dollars, before shipping and tax"
    )


class Person(BaseModel):
    person: str = Field(description="Who the gift is for")
    options: list[GiftOption] = Field(
        min_length=1, description="Possible gifts. Exactly one will be picked."
    )


def find_best_split(wallet: Wallet, people: list[Person], today: date) -> dict:
    if not people:
        raise ValueError("Add at least one person.")
    if prod(len(p.options) for p in people) > MAX_COMBINATIONS:
        raise ValueError("Too many combinations. Send fewer gift options per person.")

    # Each option becomes (store key, price in cents, card balance at that store).
    choices = []
    for p in people:
        row = []
        for o in p.options:
            card = wallet.find(o.store)
            balance = card.balance_cents if card and card.usable(today) else 0
            row.append((card.store if card else o.store, int(o.price * 100), balance))
        choices.append(row)

    def cost(picks: tuple[int, ...]) -> tuple[int, int]:
        total = 0
        left: dict[str, int] = {}
        covered = 0
        for row, i in zip(choices, picks):
            store, cents, balance = row[i]
            total += cents
            remaining = left.get(store, balance)
            used = min(remaining, cents)
            left[store] = remaining - used
            covered += used
        # Lowest out-of-pocket first. On a tie, spend less in total.
        return total - covered, total

    # Checking every combination guarantees this is the true minimum.
    best = min(product(*(range(len(r)) for r in choices)), key=cost)

    left = {c.store: c.balance_cents for c in wallet.cards if c.usable(today)}
    plan = []
    for p, row, i in zip(people, choices, best):
        store, cents, _ = row[i]
        used = min(left.get(store, 0), cents)
        if used:
            left[store] -= used
        plan.append({
            "person": p.person,
            "item": p.options[i].item,
            "store": store,
            "price": dollars(cents),
            "gift_card_pays": dollars(used),
            "you_pay": dollars(cents - used),
        })
    you_pay, total = cost(best)
    return {
        "plan": plan,
        "total": dollars(total),
        "gift_cards_pay": dollars(total - you_pay),
        "you_pay": dollars(you_pay),
        "left_on_cards": {store: dollars(c) for store, c in left.items()},
        "note": "Before shipping and tax.",
    }
