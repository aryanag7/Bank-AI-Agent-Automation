"""
In-memory seed data for the mock bank back-office app.

All names, IDs, and balances are fabricated for this exercise — no real
member or account data. Data lives in a process-local dict, so it resets
every time the app restarts, which is what we want for a repeatable demo
target.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field


@dataclass
class SubAccount:
    account_number: str
    account_type: str
    initial_deposit: float


@dataclass
class Member:
    member_id: str
    full_name: str
    savings_balance: float
    restricted: bool = False  # True => every lookup returns "permission denied"
    sub_accounts: list[SubAccount] = field(default_factory=list)


# Seeded members. 40007 is intentionally flagged "restricted" to give the
# permission-denied business outcome a real, addressable trigger (in
# addition to the global fault-mode toggle in app.py, which can force the
# same outcome for *any* member id during scripted fault-injection runs).
_SEED_MEMBERS: list[Member] = [
    Member(member_id="12345", full_name="Riley Chen", savings_balance=8942.50),
    Member(member_id="10001", full_name="Jordan Alvarez", savings_balance=4203.17),
    Member(member_id="20009", full_name="Sam Okafor", savings_balance=150.00),
    Member(member_id="40007", full_name="Casey Whitfield", savings_balance=915.40, restricted=True),
]

MEMBERS: dict[str, Member] = {m.member_id: m for m in _SEED_MEMBERS}

_account_number_seq = itertools.count(90001)


def next_account_number() -> str:
    return f"SUB-{next(_account_number_seq)}"


def reset() -> None:
    """Restore seed data. Used by tests / between demo runs."""
    global MEMBERS, _account_number_seq
    MEMBERS = {m.member_id: m for m in _SEED_MEMBERS}
    for m in MEMBERS.values():
        m.sub_accounts = []
    _account_number_seq = itertools.count(90001)
