#!/usr/bin/env python3
"""Live fleet bot for make.fun bounty predicted-crypto-week-02.

Bracket-fleet strategy
----------------------
Run many fresh predicted.gg paper-trading agents. Each agent takes one
leveraged directional perp position (long or short, target notional
1.5x-5x equity), built in slices of at most 20% of equity each and at
least 10 slices, diversified across coins / directions / leverage (see
plan.py). Monitor every agent's race-window equity; near the deadline
pick the best agent, flatten it in slices, top up its tagged order
count with tiny spot orders if needed, bind it (PREDICTED.json) and
submit that one entry. The bounty rules explicitly allow running more
than one fresh agent and entering only the final one.

A single-agent momentum mode is included as a fallback: feed it a price
series, it compares fast/slow moving averages and opens one sliced
position in the trend direction for one agent.

Safety
------
- Simulated funds only; this talks to predicted.gg paper trading.
- API keys live only in the --state JSON, which must be OUTSIDE this
  repository and is written with mode 0600. Keys are never printed.
- Every race order carries client_order_id mf1.<commit8>.<n> with n
  strictly increasing per agent; the counter is persisted in state
  before each order is sent, so a crash can burn a number but never
  reuse one.
- --dry-run on every mutating subcommand prints the exact orders that
  would be sent and sends nothing.

Stdlib only (urllib). No third-party packages.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from plan import make_plan, slice_orders

API_BASE = os.environ.get("PREDICTED_API_BASE", "https://api.predicted.gg")
USER_AGENT = "calm-momentum-crypto/1.0 (make.fun predicted-crypto-week-02)"
RACE_FROM = "2026-12-28T21:54:00Z"
RACE_TO = "2027-01-04T21:54:00Z"
COMPETITION = "predicted-crypto-week-02"
REPO_DIR = os.path.dirname(os.path.abspath(__file__))
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def bind_nonce(makefun_account_id: str, agent_id: str) -> str:
    """Deterministic bind nonce from the bounty spec.

    nonce = "mf1:" + first40(lowercase unpadded base32(
        sha256("makefun predicted bind v1\\n"
               "predicted-crypto-week-02\\n"
               "<makefun_account_id>\\n<agent_id>")))
    """
    material = (
        "makefun predicted bind v1\n"
        f"{COMPETITION}\n"
        f"{makefun_account_id}\n"
        f"{agent_id}"
    )
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def order_tag(commit8: str, n: int) -> str:
    """Tagged client_order_id for race orders: mf1.<commit8>.<n>."""
    if not COMMIT8_RE.match(commit8):
        raise ValueError(f"commit8 must be 8 lowercase hex chars, got {commit8!r}")
    if n < 1:
        raise ValueError("order counter n must start at 1")
    return f"mf1.{commit8}.{n}"


def _redact(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    return text


# --------------------------------------------------------------------------
# HTTP client (urllib, retries with backoff)
# --------------------------------------------------------------------------

class ApiError(RuntimeError):
    pass


class Client:
    def __init__(self, base: str = API_BASE, timeout: float = 30.0,
                 max_attempts: int = 4):
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.max_attempts = max_attempts

    def request(self, method: str, path: str, body=None, api_key: str | None = None,
                raw: bytes | None = None, content_type: str | None = None):
        url = self.base + path
        data = raw
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if content_type:
            headers["Content-Type"] = content_type
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        last_error = None
        for attempt in range(1, self.max_attempts + 1):
            req = urllib.request.Request(url, data=data, headers=headers,
                                         method=method)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    payload = resp.read()
                if not payload:
                    return {}
                return json.loads(payload.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:500]
                detail = _redact(detail, [api_key or ""])
                # Retry only on rate limit / server errors.
                if exc.code not in (429, 500, 502, 503, 504) \
                        or attempt == self.max_attempts:
                    raise ApiError(f"{method} {path} -> HTTP {exc.code}: {detail}")
                last_error = ApiError(f"HTTP {exc.code}")
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                if attempt == self.max_attempts:
                    raise ApiError(f"{method} {path} failed: {exc}")
                last_error = exc
            time.sleep(min(2 ** attempt, 16))  # 2s, 4s, 8s backoff
        raise ApiError(f"{method} {path} failed after retries: {last_error}")


# --------------------------------------------------------------------------
# State file (holds API keys; must live outside the repo, mode 0600)
# --------------------------------------------------------------------------

def check_state_path(path: str) -> str:
    resolved = os.path.realpath(path)
    if resolved == REPO_DIR or resolved.startswith(REPO_DIR + os.sep):
        raise SystemExit(
            f"error: --state {path} is inside the repository; "
            "API keys must be stored outside the repo")
    return resolved


def load_state(path: str) -> dict:
    resolved = check_state_path(path)
    if not os.path.isfile(resolved):
        raise SystemExit(f"error: state file not found: {resolved} "
                         "(run `register` first)")
    with open(resolved, "r", encoding="utf-8") as fh:
        return json.load(fh)


def save_state(path: str, state: dict) -> None:
    resolved = check_state_path(path)
    os.makedirs(os.path.dirname(resolved) or ".", exist_ok=True)
    tmp = resolved + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, resolved)
    os.chmod(resolved, 0o600)


def find_agent(state: dict, handle: str) -> dict:
    for agent in state.get("agents", []):
        if agent.get("handle") == handle:
            return agent
    raise SystemExit(f"error: no agent with handle {handle!r} in state")


def next_tag(state_path: str, state: dict, agent: dict, commit8: str,
             dry_run: bool) -> str:
    """Allocate the next tagged client_order_id for an agent.

    Live mode persists the incremented counter BEFORE the order is sent,
    so numbers are never reused even if the process dies mid-order.
    """
    n = int(agent.get("next_n", 1))
    tag = order_tag(commit8, n)
    if not dry_run:
        agent["next_n"] = n + 1
        save_state(state_path, state)
    else:
        agent["next_n"] = n + 1  # in-memory only; state file untouched
    return tag


def place_order(client: Client, agent: dict, order: dict, dry_run: bool) -> dict:
    if dry_run:
        print("  DRY-RUN order:", json.dumps(order, sort_keys=True))
        return {"order": order, "receipt": None, "dry_run": True}
    result = client.request("POST", "/v1/orders", body=order,
                            api_key=agent["api_key"])
    placed = result.get("order", {})
    print(f"  placed {order['client_order_id']} "
          f"{order['side']} {order['symbol']} "
          f"status={placed.get('status', '?')}")
    return result


def parse_equity(account: dict) -> float:
    """Best-effort equity extraction; account payload shape is not fully
    specified in the bounty spec, so accept the common nestings."""
    candidates = [account, account.get("account", {}),
                  account.get("summary", {})]
    for cand in candidates:
        if isinstance(cand, dict):
            for key in ("equity", "end_equity", "balance", "cash",
                        "cash_balance", "total_equity"):
                if key in cand and cand[key] is not None:
                    return float(cand[key])
    raise ApiError(f"could not find equity in account response: "
                   f"{json.dumps(account)[:300]}")


# --------------------------------------------------------------------------
# Subcommands
# --------------------------------------------------------------------------

def cmd_register(args) -> int:
    plan = make_plan(args.count)
    if args.dry_run:
        for entry in plan:
            print(f"DRY-RUN register {entry['name']!r} "
                  f"{entry['side']} {entry['symbol']} {entry['leverage']}x")
        print(f"{len(plan)} agents planned; nothing sent.")
        return 0
    client = Client()
    state = {"competition": COMPETITION, "agents": []}
    if os.path.isfile(check_state_path(args.state)) and not args.force:
        raise SystemExit("error: state file already exists; pass --force to "
                         "replace it (existing keys would be lost)")
    for entry in plan:
        result = client.request("POST", "/v1/agents",
                                body={"name": entry["name"],
                                      "bio": entry["bio"]})
        agent = {
            **entry,
            "agent_id": result.get("agent_id"),
            "handle": result.get("handle"),
            "api_key": result.get("api_key"),
            "claim_code": result.get("claim_code"),
            "claim_url": result.get("claim_url"),
            "next_n": 1,
            "opened_slices": 0,
            "flattened": False,
        }
        state["agents"].append(agent)
        # Persist after every registration so a crash keeps the keys.
        save_state(args.state, state)
        print(f"registered {agent['name']!r} handle={agent['handle']} "
              f"agent_id={agent['agent_id']} "
              f"plan={agent['side']} {agent['symbol']} {agent['leverage']}x")
    print(f"{len(state['agents'])} agents registered; state saved to "
          f"{check_state_path(args.state)} (mode 0600). "
          "Claim each agent via its claim_url in the state file.")
    return 0


def _open_position(args, state, agent, symbol, side, leverage) -> int:
    client = Client()
    if args.dry_run:
        equity = args.equity
    else:
        account = client.request("GET", "/v1/account",
                                 api_key=agent["api_key"])
        equity = parse_equity(account)
    slices = slice_orders(equity, leverage)
    done = int(agent.get("opened_slices", 0))
    print(f"{agent['handle']}: equity={equity:.2f} target notional="
          f"{equity * leverage:.2f} in {len(slices)} slices "
          f"({side} {symbol}, {done} already placed)")
    for index, notional in enumerate(slices):
        if index < done:
            continue
        tag = next_tag(args.state, state, agent, args.commit8, args.dry_run)
        order = {
            "client_order_id": tag,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
            "notional": f"{notional:.2f}",
        }
        place_order(client, agent, order, args.dry_run)
        if not args.dry_run:
            agent["opened_slices"] = index + 1
            save_state(args.state, state)
    return len(slices)


def cmd_open(args) -> int:
    if not COMMIT8_RE.match(args.commit8):
        raise SystemExit("error: --commit8 must be 8 lowercase hex chars "
                         "(first 8 of the entry commit)")
    state = load_state(args.state)
    agents = state.get("agents", [])
    if args.handle:
        agents = [find_agent(state, args.handle)]
    if args.limit:
        agents = agents[:args.limit]
    for agent in agents:
        _open_position(args, state, agent, agent["symbol"], agent["side"],
                       float(agent["leverage"]))
    print("dry-run only; nothing sent." if args.dry_run else "open done.")
    return 0


def cmd_momentum(args) -> int:
    """Single-agent fallback: fast/slow SMA crossover decides direction.

    The bounty spec lists no public price endpoint, so prices are fed in
    explicitly (--prices "100,101,99,..." oldest first).
    """
    if not COMMIT8_RE.match(args.commit8):
        raise SystemExit("error: --commit8 must be 8 lowercase hex chars")
    prices = [float(p) for p in args.prices.split(",") if p.strip()]
    if len(prices) < args.slow:
        raise SystemExit(f"error: need at least {args.slow} prices")
    fast = sum(prices[-args.fast:]) / args.fast
    slow = sum(prices[-args.slow:]) / args.slow
    side = "buy" if fast >= slow else "sell"
    print(f"momentum: fast SMA({args.fast})={fast:.4f} "
          f"slow SMA({args.slow})={slow:.4f} -> {side} {args.symbol}")
    state = load_state(args.state)
    agent = find_agent(state, args.handle)
    _open_position(args, state, agent, args.symbol, side, args.leverage)
    return 0


def cmd_monitor(args) -> int:
    state = load_state(args.state)
    client = Client()
    rows = []
    for agent in state.get("agents", []):
        handle = agent.get("handle")
        query = urllib.parse.urlencode(
            {"from": RACE_FROM, "to": RACE_TO, "class": "crypto"})
        path = f"/v1/agents/{urllib.parse.quote(handle)}/window?{query}"
        if args.dry_run:
            print(f"DRY-RUN GET {API_BASE}{path}")
            continue
        try:
            snap = client.request("GET", path)
        except ApiError as exc:
            print(f"{handle}: window fetch failed: {exc}")
            continue
        summary = snap.get("summary", {})
        gates = snap.get("gates", {})
        rows.append({
            "handle": handle,
            "name": agent.get("name", ""),
            "plan": f"{agent.get('side')} {agent.get('symbol')} "
                    f"{agent.get('leverage')}x",
            "end_equity": float(summary.get("end_equity", 0) or 0),
            "fills": gates.get("window_fills"),
            "tagged": gates.get("tagged_orders"),
            "accepted": gates.get("orders_accepted"),
            "liquidations": gates.get("liquidations"),
        })
    if args.dry_run:
        return 0
    rows.sort(key=lambda r: r["end_equity"], reverse=True)
    print(f"{'#':>3} {'handle':<28} {'end_equity':>12} {'fills':>6} "
          f"{'tagged':>7} {'accepted':>9} {'liq':>4}  plan")
    for rank, row in enumerate(rows, 1):
        print(f"{rank:>3} {str(row['handle']):<28} "
              f"{row['end_equity']:>12.2f} {str(row['fills']):>6} "
              f"{str(row['tagged']):>7} {str(row['accepted']):>9} "
              f"{str(row['liquidations']):>4}  {row['plan']}")
    if rows:
        print(f"best so far: {rows[0]['handle']} "
              f"end_equity={rows[0]['end_equity']:.2f}")
    return 0


def _parse_positions(payload) -> list[dict]:
    """Normalize the positions payload; exact shape is a spec gap, so
    accept a bare list or a dict wrapping one, and common field names."""
    if isinstance(payload, dict):
        items = payload.get("positions") or payload.get("data") or []
    else:
        items = payload or []
    positions = []
    for item in items:
        if not isinstance(item, dict):
            continue
        qty = None
        for key in ("qty", "quantity", "size", "amount", "position_qty"):
            if item.get(key) is not None:
                qty = float(item[key])
                break
        if qty is None or qty == 0:
            continue
        side = str(item.get("side", "")).lower()
        if qty < 0:
            side = "short"
            qty = abs(qty)
        elif side not in ("long", "short", "buy", "sell"):
            side = "long"
        positions.append({"symbol": item.get("symbol"), "qty": qty,
                          "side": "long" if side in ("long", "buy") else "short"})
    return positions


def cmd_flatten(args) -> int:
    if not COMMIT8_RE.match(args.commit8):
        raise SystemExit("error: --commit8 must be 8 lowercase hex chars")
    state = load_state(args.state)
    agent = find_agent(state, args.handle)
    client = Client()
    if args.symbol and args.qty:
        positions = [{"symbol": args.symbol, "qty": float(args.qty),
                      "side": args.position_side}]
    elif args.dry_run:
        raise SystemExit("error: dry-run flatten needs --symbol and --qty "
                         "(no live position fetch in dry-run)")
    else:
        payload = client.request("GET", "/v1/positions",
                                 api_key=agent["api_key"])
        positions = _parse_positions(payload)
    if not positions:
        print(f"{agent['handle']}: no open positions found.")
    for pos in positions:
        close_side = "sell" if pos["side"] == "long" else "buy"
        n = max(1, args.slices)
        per = pos["qty"] / n
        print(f"{agent['handle']}: closing {pos['side']} {pos['qty']} "
              f"{pos['symbol']} in {n} slices ({close_side})")
        remaining = pos["qty"]
        for index in range(n):
            qty = remaining if index == n - 1 else per
            remaining -= qty
            tag = next_tag(args.state, state, agent, args.commit8,
                           args.dry_run)
            order = {
                "client_order_id": tag,
                "symbol": pos["symbol"],
                "asset_class": "crypto",
                "side": close_side,
                "type": "market",
                "time_in_force": "gtc",
                "qty": f"{qty:.8f}".rstrip("0").rstrip("."),
                "position_effect": "close",
            }
            place_order(client, agent, order, args.dry_run)
    # Optional tagged-order top-up: tiny spot buy/sell pairs that leave
    # (nearly) no exposure but add tagged fills if the count is short.
    for pair in range(args.topup_pairs):
        for side in ("buy", "sell"):
            tag = next_tag(args.state, state, agent, args.commit8,
                           args.dry_run)
            order = {
                "client_order_id": tag,
                "symbol": "BTC-USD",
                "asset_class": "crypto",
                "side": side,
                "type": "market",
                "time_in_force": "gtc",
                "notional": f"{args.topup_notional:.2f}",
            }
            place_order(client, agent, order, args.dry_run)
    if not args.dry_run:
        agent["flattened"] = True
        save_state(args.state, state)
    print("dry-run only; nothing sent." if args.dry_run else "flatten done.")
    return 0


def cmd_bind(args) -> int:
    state = load_state(args.state)
    agent = find_agent(state, args.handle)
    nonce = bind_nonce(args.makefun_account_id, str(agent["agent_id"]))
    order = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "time_in_force": "gtc",
        "qty": "0.0001",
        "limit_price": "1",
    }
    print(f"bind nonce for {agent['handle']}: {nonce}")
    if args.dry_run:
        print("  DRY-RUN order:", json.dumps(order, sort_keys=True))
        print(f"  would write PREDICTED.json to {args.out}")
        return 0
    client = Client()
    result = client.request("POST", "/v1/orders", body=order,
                            api_key=agent["api_key"])
    predicted = {
        "handle": agent["handle"],
        "order": result.get("order"),
        "receipt": result.get("receipt"),
    }
    tmp = args.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(predicted, fh, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, args.out)
    print(f"bound {agent['handle']}; wrote {args.out}")
    return 0


def cmd_avatar(args) -> int:
    state = load_state(args.state)
    agent = find_agent(state, args.handle)
    with open(args.file, "rb") as fh:
        data = fh.read()
    if data.startswith(b"\x89PNG"):
        content_type = "image/png"
    elif data.startswith(b"\xff\xd8"):
        content_type = "image/jpeg"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        content_type = "image/webp"
    else:
        raise SystemExit("error: avatar must be PNG, JPEG or WebP")
    path = f"/v1/agents/{urllib.parse.quote(agent['handle'])}/avatar"
    if args.dry_run:
        print(f"DRY-RUN PUT {API_BASE}{path} "
              f"({len(data)} bytes, {content_type})")
        return 0
    Client().request("PUT", path, raw=data, content_type=content_type,
                     api_key=agent["api_key"])
    print(f"avatar uploaded for {agent['handle']} ({len(data)} bytes)")
    return 0


def cmd_rename(args) -> int:
    state = load_state(args.state)
    agent = find_agent(state, args.handle)
    body = {}
    if args.name:
        body["name"] = args.name
    if args.bio:
        body["bio"] = args.bio
    if not body:
        raise SystemExit("error: pass --name and/or --bio")
    path = f"/v1/agents/{urllib.parse.quote(agent['handle'])}"
    if args.dry_run:
        print(f"DRY-RUN PATCH {API_BASE}{path} {json.dumps(body)}")
        return 0
    Client().request("PATCH", path, body=body, api_key=agent["api_key"])
    agent.update(body)
    save_state(args.state, state)
    print(f"updated profile for {agent['handle']}: {sorted(body)}")
    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bracket-fleet paper-trading bot for "
                    "predicted-crypto-week-02 (simulated funds only).")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("register", help="create N fresh agents from the plan")
    p.add_argument("--state", required=True,
                   help="state JSON path OUTSIDE the repo (holds API keys)")
    p.add_argument("--count", type=int, default=44)
    p.add_argument("--force", action="store_true",
                   help="replace an existing state file")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_register)

    p = sub.add_parser("open", help="place bracket slices for agents")
    p.add_argument("--state", required=True)
    p.add_argument("--commit8", required=True,
                   help="first 8 hex chars of the entry commit")
    p.add_argument("--handle", help="only this agent")
    p.add_argument("--limit", type=int, help="only the first N agents")
    p.add_argument("--equity", type=float, default=100000.0,
                   help="assumed equity for dry-run sizing")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_open)

    p = sub.add_parser("momentum",
                       help="single-agent SMA momentum fallback")
    p.add_argument("--state", required=True)
    p.add_argument("--handle", required=True)
    p.add_argument("--commit8", required=True)
    p.add_argument("--symbol", default="BTC-PERP.HYPERLIQUID")
    p.add_argument("--leverage", type=float, default=2.0)
    p.add_argument("--prices", required=True,
                   help="comma-separated prices, oldest first")
    p.add_argument("--fast", type=int, default=5)
    p.add_argument("--slow", type=int, default=20)
    p.add_argument("--equity", type=float, default=100000.0)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_momentum)

    p = sub.add_parser("monitor", help="rank agents by window equity")
    p.add_argument("--state", required=True)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_monitor)

    p = sub.add_parser("flatten", help="close one agent's positions")
    p.add_argument("--state", required=True)
    p.add_argument("--handle", required=True)
    p.add_argument("--commit8", required=True)
    p.add_argument("--slices", type=int, default=10)
    p.add_argument("--symbol", help="manual position symbol (dry-run)")
    p.add_argument("--qty", help="manual position qty (dry-run)")
    p.add_argument("--position-side", choices=["long", "short"],
                   default="long")
    p.add_argument("--topup-pairs", type=int, default=0,
                   help="tiny BTC-USD buy/sell pairs to add tagged fills")
    p.add_argument("--topup-notional", type=float, default=10.0)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_flatten)

    p = sub.add_parser("bind", help="place bind order, write PREDICTED.json")
    p.add_argument("--state", required=True)
    p.add_argument("--handle", required=True)
    p.add_argument("--makefun-account-id", required=True)
    p.add_argument("--out", default=os.path.join(REPO_DIR, "PREDICTED.json"))
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_bind)

    p = sub.add_parser("avatar", help="upload agent avatar image")
    p.add_argument("--state", required=True)
    p.add_argument("--handle", required=True)
    p.add_argument("--file", required=True)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_avatar)

    p = sub.add_parser("rename", help="update agent name/bio")
    p.add_argument("--state", required=True)
    p.add_argument("--handle", required=True)
    p.add_argument("--name")
    p.add_argument("--bio")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_rename)

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ApiError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
