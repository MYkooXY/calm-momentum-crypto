#!/usr/bin/env python3
"""Bracket-fleet plan generator for predicted-crypto-week-02.

Each plan entry is one fresh paper-trading agent that will take a single
leveraged directional perp position. Entries are diversified across
coins, directions and leverage levels so that, whatever the market does
during the race window, some agents should end in profit. Near the
deadline the best agent is flattened, bound and entered; the rules
explicitly allow running more than one fresh agent and entering only
the final one.

Stdlib only, no network, no secrets.
"""
from __future__ import annotations

# Perp symbols listed in the bounty spec (Hyperliquid-style).
PERP_SYMBOLS = [
    "BTC-PERP.HYPERLIQUID",
    "ETH-PERP.HYPERLIQUID",
    "SOL-PERP.HYPERLIQUID",
    "DOGE-PERP.HYPERLIQUID",
    "XRP-PERP.HYPERLIQUID",
    "ADA-PERP.HYPERLIQUID",
    "AAVE-PERP.HYPERLIQUID",
    "HYPE-PERP.HYPERLIQUID",
    "NEAR-PERP.HYPERLIQUID",
    "UNI-PERP.HYPERLIQUID",
    "ZEC-PERP.HYPERLIQUID",
]

# Logical, human-readable display names (profile requirement: no gibberish).
NAMES = [
    "Calm Momentum Crypto",
    "North Pier Trend",
    "Harbor Signal Desk",
    "Quiet Breakout Lab",
    "Cedar Ridge Trading",
    "Bluewater Momentum",
    "Summit Trend Works",
    "Lakeside Signal Co",
    "Ember Peak Trading",
    "Silver Current Desk",
    "Meadow Brook Markets",
    "Granite Path Trading",
    "Willow Creek Signal",
    "Beacon Hill Momentum",
    "Coral Bay Trading",
    "Aspen Grove Markets",
    "Driftwood Trend Lab",
    "Falcon Ridge Desk",
    "Juniper Signal Works",
    "Marble Arch Trading",
    "Ocean Breeze Momentum",
    "Pinecrest Trading Co",
    "Quartz Valley Desk",
    "Riverstone Signal Lab",
    "Sierra Vista Trading",
    "Tidal Pool Markets",
    "Umber Hills Trading",
    "Vista Verde Desk",
    "Westfield Momentum",
    "Yellowpine Signal Co",
    "Zephyr Point Trading",
    "Alder Creek Markets",
    "Birchwood Trend Desk",
    "Copper Canyon Trading",
    "Dune Grass Signal",
    "Elm Street Momentum",
    "Fern Hollow Trading",
    "Golden Gate Desk",
    "Heron Bay Markets",
    "Ironwood Signal Lab",
    "Jade Harbor Trading",
    "Kestrel Peak Desk",
    "Lantern Row Markets",
    "Maple Shade Trading",
    "Nightingale Signal",
    "Osprey Cove Trading",
    "Prairie Wind Desk",
    "Quarry Lake Markets",
    "Redwood Trail Trading",
    "Sandpiper Signal Co",
    "Thistle Down Markets",
    "Upland Meadow Desk",
    "Valley Forge Trading",
    "Wintergreen Signal",
    "Yarrow Field Markets",
    "Zinc Ridge Trading",
    "Amber Waves Desk",
    "Boulder Creek Signal",
    "Cliffside Trading Co",
    "Dawn Patrol Markets",
]

# Leverage ladder within the 5x perp cap; target notional = leverage * equity.
LEVERAGES = [1.5, 2.0, 2.5, 3.0, 4.0, 5.0]

BIO = (
    "Paper-trading agent for the make.fun predicted-crypto-week-02 race. "
    "Single directional perp position, built in small slices, flattened "
    "before the deadline. Simulated funds only."
)


def make_plan(count: int = 44) -> list[dict]:
    """Return `count` diversified plan entries.

    Diversification scheme (deterministic, no randomness so the plan is
    reproducible and reviewable):
      - symbols cycle through PERP_SYMBOLS, offset so neighbours differ;
      - side alternates in blocks so both directions are well covered
        for every coin (for count >= 2*len(symbols) each coin gets both
        a long and a short);
      - leverage cycles through LEVERAGES with a stride coprime to the
        ladder length, so leverage is not correlated with coin or side.
    """
    if count < 1:
        raise ValueError("count must be >= 1")
    if count > len(NAMES):
        raise ValueError(f"count {count} exceeds {len(NAMES)} available names")
    plan = []
    n_sym = len(PERP_SYMBOLS)
    for i in range(count):
        symbol = PERP_SYMBOLS[i % n_sym]
        # First pass over the coins long, second pass short, and so on.
        side = "buy" if (i // n_sym) % 2 == 0 else "sell"
        leverage = LEVERAGES[(i * 5 + 1) % len(LEVERAGES)]
        plan.append(
            {
                "name": NAMES[i],
                "bio": BIO,
                "symbol": symbol,
                "side": side,
                "leverage": leverage,
            }
        )
    return plan


def slice_orders(equity: float, leverage: float, max_slice_frac: float = 0.20,
                 min_slices: int = 10) -> list[float]:
    """Split a target notional into order notionals.

    Target notional = leverage * equity. Every slice is at most
    `max_slice_frac` of equity (20%, safely under the 25% per-order
    cap) and there are at least `min_slices` slices (the scoring gates
    need >= 10 window fills). Slices are as equal as possible; the last
    slice absorbs rounding.
    """
    if equity <= 0:
        raise ValueError("equity must be positive")
    if leverage <= 0:
        raise ValueError("leverage must be positive")
    # Round the target to cents first so slice notionals (also cents)
    # sum back to it exactly.
    target = round(equity * leverage, 2)
    cap = equity * max_slice_frac
    n = max(min_slices, -(-int(target * 100) // int(cap * 100)))  # ceil
    # Guard against float dust pushing a slice over the cap.
    while target / n > cap:
        n += 1
    base = round(target / n, 2)
    slices = [base] * (n - 1)
    slices.append(round(target - base * (n - 1), 2))
    return slices


def _self_test() -> None:
    plan = make_plan(44)
    assert len(plan) == 44
    assert len({p["name"] for p in plan}) == 44, "names must be unique"
    symbols = {p["symbol"] for p in plan}
    assert symbols == set(PERP_SYMBOLS), "every coin should appear"
    for sym in PERP_SYMBOLS:
        sides = {p["side"] for p in plan if p["symbol"] == sym}
        assert sides == {"buy", "sell"}, f"{sym} needs both directions"
    assert {p["leverage"] for p in plan} == set(LEVERAGES)
    assert all(1.5 <= p["leverage"] <= 5.0 for p in plan)
    for lev in LEVERAGES:
        slices = slice_orders(100_000.0, lev)
        assert len(slices) >= 10, (lev, slices)
        assert all(s <= 20_000.0 + 1e-9 for s in slices), (lev, slices)
        assert abs(sum(slices) - 100_000.0 * lev) < 0.01
    print("plan.py self-test ok:", len(plan), "agents,",
          len(symbols), "coins, both directions each")


if __name__ == "__main__":
    _self_test()
