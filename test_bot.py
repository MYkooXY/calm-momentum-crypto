#!/usr/bin/env python3
"""Offline unit tests for the predicted-crypto-week-02 entry.

No network, no API keys, no real orders. Run: python3 test_bot.py
"""
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bot import bind_nonce, order_tag, _parse_positions, parse_equity
from plan import LEVERAGES, PERP_SYMBOLS, make_plan, slice_orders

HERE = os.path.dirname(os.path.abspath(__file__))


class TestBindNonce(unittest.TestCase):
    def test_format(self):
        nonce = bind_nonce("acct-123", "agent-456")
        self.assertTrue(nonce.startswith("mf1:"))
        body = nonce[4:]
        self.assertEqual(len(body), 40)
        # lowercase unpadded base32 alphabet
        self.assertRegex(body, r"^[a-z2-7]{40}$")

    def test_deterministic(self):
        self.assertEqual(bind_nonce("a", "b"), bind_nonce("a", "b"))

    def test_inputs_matter(self):
        base = bind_nonce("acct", "agent")
        self.assertNotEqual(base, bind_nonce("acct2", "agent"))
        self.assertNotEqual(base, bind_nonce("acct", "agent2"))


class TestOrderTag(unittest.TestCase):
    def test_format(self):
        self.assertEqual(order_tag("0123abcd", 1), "mf1.0123abcd.1")
        self.assertEqual(order_tag("deadbeef", 42), "mf1.deadbeef.42")
        self.assertRegex(order_tag("0123abcd", 7), r"^mf1\.[0-9a-f]{8}\.\d+$")

    def test_rejects_bad_commit8(self):
        for bad in ("", "xyz", "0123ABCd", "0123abcde", "0123abc"):
            with self.assertRaises(ValueError):
                order_tag(bad, 1)

    def test_rejects_bad_counter(self):
        with self.assertRaises(ValueError):
            order_tag("0123abcd", 0)


class TestPlan(unittest.TestCase):
    def test_diversification(self):
        plan = make_plan(44)
        self.assertEqual(len(plan), 44)
        self.assertEqual(len({p["name"] for p in plan}), 44)
        self.assertEqual({p["symbol"] for p in plan}, set(PERP_SYMBOLS))
        for sym in PERP_SYMBOLS:
            sides = {p["side"] for p in plan if p["symbol"] == sym}
            self.assertEqual(sides, {"buy", "sell"}, sym)
        self.assertEqual({p["leverage"] for p in plan}, set(LEVERAGES))
        for entry in plan:
            self.assertGreaterEqual(entry["leverage"], 1.5)
            self.assertLessEqual(entry["leverage"], 5.0)
            self.assertTrue(entry["name"].replace(" ", "").isalpha())

    def test_small_plan(self):
        plan = make_plan(3)
        self.assertEqual(len(plan), 3)
        self.assertEqual(len({p["symbol"] for p in plan}), 3)

    def test_rejects_bad_count(self):
        with self.assertRaises(ValueError):
            make_plan(0)
        with self.assertRaises(ValueError):
            make_plan(10_000)


class TestSlices(unittest.TestCase):
    def test_slice_rules_all_leverages(self):
        equity = 100_000.0
        for lev in LEVERAGES:
            slices = slice_orders(equity, lev)
            self.assertGreaterEqual(len(slices), 10, lev)
            for s in slices:
                self.assertLessEqual(s, 0.20 * equity + 1e-9, (lev, s))
                self.assertGreater(s, 0)
            self.assertAlmostEqual(sum(slices), equity * lev, places=2)

    def test_high_leverage_needs_more_slices(self):
        # 5x target with 20%-of-equity cap needs at least 25 slices.
        self.assertGreaterEqual(len(slice_orders(50_000.0, 5.0)), 25)

    def test_odd_equity(self):
        slices = slice_orders(99_999.99, 2.5)
        self.assertGreaterEqual(len(slices), 10)
        self.assertTrue(all(s <= 0.20 * 99_999.99 + 1e-9 for s in slices))
        # Slice notionals are whole cents, so the sum matches the
        # cent-rounded target (the raw target ends in half a cent).
        self.assertAlmostEqual(sum(slices), round(99_999.99 * 2.5, 2),
                               delta=0.01)


class TestParsing(unittest.TestCase):
    def test_parse_equity_shapes(self):
        self.assertEqual(parse_equity({"equity": "123.5"}), 123.5)
        self.assertEqual(parse_equity({"account": {"balance": 10}}), 10.0)
        with self.assertRaises(Exception):
            parse_equity({"nope": 1})

    def test_parse_positions_shapes(self):
        payload = {"positions": [
            {"symbol": "BTC-PERP.HYPERLIQUID", "qty": "0.5", "side": "long"},
            {"symbol": "ETH-PERP.HYPERLIQUID", "quantity": -2},
            {"symbol": "SOL-PERP.HYPERLIQUID", "qty": 0},
        ]}
        positions = _parse_positions(payload)
        self.assertEqual(len(positions), 2)
        self.assertEqual(positions[0]["side"], "long")
        self.assertEqual(positions[1]["side"], "short")
        self.assertEqual(positions[1]["qty"], 2.0)
        self.assertEqual(_parse_positions([]), [])


class TestMainCopy(unittest.TestCase):
    def run_main(self, bot_dir, out_dir):
        env = dict(os.environ, MAKEFUN_BOT_DIR=bot_dir,
                   MAKEFUN_OUTPUT_DIR=out_dir)
        return subprocess.run(
            [sys.executable, os.path.join(HERE, "main.py")],
            env=env, capture_output=True, text=True, timeout=30)

    def test_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            bot_dir = os.path.join(tmp, "bot")
            out_dir = os.path.join(tmp, "out")
            os.makedirs(bot_dir)
            payload = {"handle": "demo", "order": {"id": 1},
                       "receipt": {"sig": "x"}}
            with open(os.path.join(bot_dir, "PREDICTED.json"), "w") as fh:
                json.dump(payload, fh)
            result = self.run_main(bot_dir, out_dir)
            self.assertEqual(result.returncode, 0, result.stderr)
            dst = os.path.join(out_dir, "PREDICTED.json")
            with open(dst) as fh:
                self.assertEqual(json.load(fh), payload)
            self.assertEqual(stat.S_IMODE(os.stat(dst).st_mode), 0o644)
            # no temp file left behind
            self.assertEqual(os.listdir(out_dir), ["PREDICTED.json"])

    def test_missing_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_main(os.path.join(tmp, "nope"),
                                   os.path.join(tmp, "out"))
            self.assertEqual(result.returncode, 1)
            self.assertIn("PREDICTED.json not found", result.stderr)


class TestDryRunCli(unittest.TestCase):
    """Exercise bot.py CLI in dry-run mode only (no network)."""

    def run_bot(self, *argv):
        return subprocess.run(
            [sys.executable, os.path.join(HERE, "bot.py"), *argv],
            capture_output=True, text=True, timeout=30)

    def write_state(self, tmp):
        state_path = os.path.join(tmp, "state.json")
        state = {"agents": [{
            "name": "Calm Momentum Crypto", "bio": "demo",
            "symbol": "BTC-PERP.HYPERLIQUID", "side": "buy",
            "leverage": 2.0, "agent_id": "agent-1", "handle": "demo-1",
            "api_key": "test-key-not-real", "next_n": 1,
            "opened_slices": 0, "flattened": False,
        }]}
        with open(state_path, "w") as fh:
            json.dump(state, fh)
        return state_path

    def test_register_dry_run(self):
        result = self.run_bot("register", "--state", "/tmp/unused-state.json",
                              "--count", "4", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("4 agents planned", result.stdout)
        self.assertNotIn("api_key", result.stdout)

    def test_open_dry_run_tags(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = self.write_state(tmp)
            result = self.run_bot("open", "--state", state_path,
                                  "--commit8", "0123abcd", "--dry-run")
            self.assertEqual(result.returncode, 0, result.stderr)
            tags = re.findall(r"mf1\.0123abcd\.(\d+)", result.stdout)
            self.assertGreaterEqual(len(tags), 10)
            self.assertEqual([int(t) for t in tags],
                             list(range(1, len(tags) + 1)))
            self.assertNotIn("test-key-not-real", result.stdout)
            # dry-run must not mutate the state file
            with open(state_path) as fh:
                self.assertEqual(json.load(fh)["agents"][0]["next_n"], 1)

    def test_flatten_and_bind_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = self.write_state(tmp)
            result = self.run_bot(
                "flatten", "--state", state_path, "--handle", "demo-1",
                "--commit8", "0123abcd", "--symbol", "BTC-PERP.HYPERLIQUID",
                "--qty", "1.0", "--topup-pairs", "1", "--dry-run")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("position_effect", result.stdout)
            result = self.run_bot(
                "bind", "--state", state_path, "--handle", "demo-1",
                "--makefun-account-id", "acct-1", "--dry-run")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(bind_nonce("acct-1", "agent-1"), result.stdout)

    def test_state_inside_repo_refused(self):
        inside = os.path.join(HERE, "state.json")
        result = self.run_bot("monitor", "--state", inside, "--dry-run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("inside the repository", result.stderr + result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
