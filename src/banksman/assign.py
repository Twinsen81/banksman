"""Joint requests: one resource, and the accounts on it, for each part of a request.

A run that needs several resources at the same time gets them all or none. Two runs that each
hold a part of what the other needs would otherwise wait for each other. A resource and an
account go to one part only. Each part takes its options in the order of choice, and an
earlier part chooses before a later one. Some options also take a place, such as an emulator
that must be started while only a limited number may run.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations

from banksman.errors import BanksmanError

MAX_PARTS = 8
MAX_ACCOUNTS = 10
# The search runs under the lock of the lease store, and other commands wait at most 10 seconds
# for that lock. Requests of a usual size need milliseconds, but parts that match up to 1000
# instances each could need many seconds to prove that they cannot be met together.
MAX_SEARCH_SECONDS = 1.0


@dataclass(frozen=True)
class Option:
    resource: str
    # The accounts on the resource that the part may get, in the order of choice.
    accounts: tuple[str, ...] = ()
    # Whether the option takes one of the places of the request.
    place: bool = False


@dataclass(frozen=True)
class Part:
    # The resources that the part may get, in the order of choice.
    options: tuple[Option, ...]
    # How many accounts on its resource the part needs.
    accounts: int = 0


@dataclass(frozen=True)
class Pick:
    resource: str
    accounts: tuple[str, ...] = ()


class TooComplex(BanksmanError):
    """The search for an assignment took too long."""


def assign(parts: Sequence[Part], places: int | None = None) -> list[Pick] | None:
    """Return one pick for each part, or None when the parts cannot all be met together.

    `places` is how many of the picks may be options that take a place, or None for any number.
    """
    return _Search(parts).run(places)


class _Search:
    def __init__(self, parts: Sequence[Part]) -> None:
        self.parts = parts
        self.deadline = time.monotonic() + MAX_SEARCH_SECONDS

    def run(self, places: int | None) -> list[Pick] | None:
        return self._pick(0, frozenset(), frozenset(), places)

    def _pick(
        self,
        index: int,
        resources: frozenset[str],
        accounts: frozenset[str],
        places: int | None,
    ) -> list[Pick] | None:
        if index == len(self.parts):
            return []
        if time.monotonic() > self.deadline:
            raise TooComplex(
                "banksman cannot find resources for this request in time: ask for fewer parts,"
                " or make the clauses of the parts more specific"
            )
        # Without this check, parts that match the same resources could make the search try
        # every order of those resources before it finds that a later part cannot be met.
        if not self._possible(index, resources, accounts, places):
            return None
        part = self.parts[index]
        for option in part.options:
            if option.resource in resources or (option.place and places == 0):
                continue
            left = places - 1 if places is not None and option.place else places
            free = [account for account in option.accounts if account not in accounts]
            for chosen in combinations(free, part.accounts):
                rest = self._pick(
                    index + 1, resources | {option.resource}, accounts | set(chosen), left
                )
                if rest is not None:
                    return [Pick(option.resource, chosen), *rest]
        return None

    def _possible(
        self,
        index: int,
        resources: frozenset[str],
        accounts: frozenset[str],
        places: int | None,
    ) -> bool:
        # Three necessary conditions, each a matching: every part that is left gets its own
        # resource with enough free accounts on it, every account that the parts need is a
        # different account, and the places are enough for the parts that cannot get a resource
        # without one.
        hosts: list[list[str]] = []
        placeless: list[list[str]] = []
        seats: list[list[str]] = []
        for part in self.parts[index:]:
            usable = [
                option
                for option in part.options
                if option.resource not in resources
                and not (option.place and places == 0)
                and sum(account not in accounts for account in option.accounts) >= part.accounts
            ]
            hosts.append([option.resource for option in usable])
            placeless.append([option.resource for option in usable if not option.place])
            reachable = list(
                dict.fromkeys(
                    account
                    for option in usable
                    for account in option.accounts
                    if account not in accounts
                )
            )
            seats.extend([reachable] * part.accounts)
        if places is not None and len(placeless) - _matching(placeless) > places:
            return False
        return _matching(hosts) == len(hosts) and _matching(seats) == len(seats)


def _matching(demands: Sequence[Sequence[str]]) -> int:
    """Return how many demands can each get their own item from their list at the same time."""
    owner: dict[str, int] = {}

    def augment(demand: int, seen: set[str]) -> bool:
        for item in demands[demand]:
            if item in seen:
                continue
            seen.add(item)
            if item not in owner or augment(owner[item], seen):
                owner[item] = demand
                return True
        return False

    return sum(augment(demand, set()) for demand in range(len(demands)))
