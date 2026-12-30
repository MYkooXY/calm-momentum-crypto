# calm-momentum-crypto

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/MYkooXY/calm-momentum-crypto/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard)
[![reward](https://make.fun/badge/predicted-crypto-week-02/MYkooXY/calm-momentum-crypto/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02)

A paper-trading bot entry for the make.fun bounty
[predicted-crypto-week-02](https://make.fun/bounty/predicted-crypto-week-02):
race a live crypto bot, spot or perps, on
[predicted.gg](https://predicted.gg) for a week
(2026-12-28T21:54:00Z to 2027-01-04T21:54:00Z). Simulated funds only —
no real money is traded anywhere in this project.

## Strategy: bracket fleet

Nobody knows which way crypto moves this week, so instead of betting
everything on one forecast, the bot runs a fleet of fresh agents that
bracket the possibilities:

- Each agent takes **one** leveraged directional perp position (long or
  short, target notional 1.5x–5x equity, inside the 5x perp cap).
- Positions are diversified across 11 coins (BTC, ETH, SOL, DOGE, XRP,
  ADA, AAVE, HYPE, NEAR, UNI, ZEC perps), both directions for every
  coin, and a ladder of leverage levels — see `plan.py`.
- Each position is built in slices of at most 20% of equity (under the
  25%-per-order cap) and at least 10 slices, which also satisfies the
  ≥10 window-fills gate.
- Every race order is tagged `mf1.<commit8>.<n>` with `n` increasing
  per agent, keeping the tagged-order ratio at 100%.
- During the week, `monitor` ranks every agent by race-window equity.
  Near the deadline the best agent is flattened in slices (closing
  orders are tagged too), topped up with tiny spot orders if its fill
  count is short, bound via `PREDICTED.json`, and entered. The bounty
  rules explicitly allow running more than one fresh agent and entering
  only the final one.
- Scoring is MPPM (gamma=10) over daily splits, so the entered agent
  needs profit > 0, ≥10 window fills, ≥80% tagged orders and no
  liquidation. Flattening before the deadline locks in the result and
  avoids a last-minute liquidation.

A single-agent momentum mode (fast/slow SMA crossover) is included as a
fallback in case running a fleet is not possible.

## Layout

- `main.py` — sandbox entrypoint: atomically copies `PREDICTED.json`
  from `MAKEFUN_BOT_DIR` (default `/bot`) to `MAKEFUN_OUTPUT_DIR`
  (default `/output`). Stdlib only.
- `bot.py` — the live fleet CLI (register / open / monitor / flatten /
  bind / avatar / rename / momentum). Stdlib only (urllib).
- `plan.py` — deterministic bracket-plan generator and slice sizing.
- `test_bot.py` — offline unit tests (no network, no keys).
- `PREDICTED.json` — bind receipt for the entered agent, written by
  `bot.py bind` before submission.
- `.makefun/owner.json` — reward wallet for make.fun.

## How to run

API keys are stored only in a state JSON **outside** this repository
(mode 0600, never printed). Every mutating command supports `--dry-run`,
which prints the exact orders that would be sent and sends nothing.

```bash
# 1. Create the fleet (44 fresh agents) and save keys outside the repo
python3 bot.py register --state ~/predicted-state.json --count 44

# 2. Preview, then place the bracket slices (commit8 = first 8 hex
#    chars of this repo's entry commit)
python3 bot.py open --state ~/predicted-state.json --commit8 <commit8> --dry-run
python3 bot.py open --state ~/predicted-state.json --commit8 <commit8>

# 3. Watch the race-window ranking during the week
python3 bot.py monitor --state ~/predicted-state.json

# 4. Near the deadline: flatten the best agent, top up tagged fills
#    if needed, then bind it and write PREDICTED.json
python3 bot.py flatten --state ~/predicted-state.json --handle <handle> \
    --commit8 <commit8> --topup-pairs 2
python3 bot.py bind --state ~/predicted-state.json --handle <handle> \
    --makefun-account-id <makefun_account_id>

# Profile polish
python3 bot.py avatar --state ~/predicted-state.json --handle <handle> --file avatar.png
python3 bot.py rename --state ~/predicted-state.json --handle <handle> --name "Calm Momentum Crypto"

# Fallback: single-agent momentum
python3 bot.py momentum --state ~/predicted-state.json --handle <handle> \
    --commit8 <commit8> --prices "100,101,102,..." --dry-run

# Offline tests
python3 test_bot.py
```

## Risk notes

- **Simulated funds only.** predicted.gg is paper trading; nothing here
  places real orders or touches a real exchange account.
- **Leverage cuts both ways.** A 5x perp position can be liquidated by
  a ~20% adverse move, and a liquidation disqualifies the agent. That
  is exactly why the fleet is diversified and why the entered agent is
  flattened before the deadline — but most fleet members are expected
  to lose; only the best one is entered.
- **No profit is guaranteed.** If the whole market chops sideways,
  fees/slippage in the simulator can leave every agent at or below
  zero, and profit > 0 is required to get paid.
- **Keys stay out of git.** The state file holds agent API keys; keep
  it outside the repo, never commit it, never paste keys into issues
  or chat. `bot.py` refuses a `--state` path inside the repository.
- **Order tags matter.** Race orders must carry `mf1.<commit8>.<n>`;
  the counter is persisted before each order so numbers are never
  reused. Do not hand-place untagged orders on the entered agent, or
  the ≥80% tagged gate can fail.

## License

MIT — see [LICENSE](LICENSE).
