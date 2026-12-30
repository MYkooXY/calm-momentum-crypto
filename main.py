#!/usr/bin/env python3
"""Sandbox entrypoint for the predicted-crypto-week-02 entry.

Copies PREDICTED.json from the bot directory to the output directory
atomically: write to a temp file in the output directory, fsync, set
mode 0644, then os.replace() into place so a reader never sees a
half-written file. The payload is checked to be valid JSON; an empty
placeholder object is copied with a warning rather than failing, so
the sandbox plumbing can be exercised before the real bind receipt
exists. Stdlib only. Exits 0 on success, 1 with a clear message if
the source is missing or is not valid JSON.
"""
import json
import os
import sys


def main() -> int:
    bot_dir = os.environ.get("MAKEFUN_BOT_DIR", "/bot")
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    src = os.path.join(bot_dir, "PREDICTED.json")
    if not os.path.isfile(src):
        print(f"error: PREDICTED.json not found at {src}", file=sys.stderr)
        return 1
    with open(src, "rb") as fh:
        data = fh.read()
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"error: {src} is not valid JSON: {exc}", file=sys.stderr)
        return 1
    if payload == {}:
        print("warning: PREDICTED.json is still the empty placeholder; "
              "run `bot.py bind` before submitting", file=sys.stderr)
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, "PREDICTED.json")
    if os.path.realpath(src) == os.path.realpath(dst):
        print(f"{src} is already the output file; nothing to copy")
        return 0
    tmp = os.path.join(out_dir, f".PREDICTED.json.tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    print(f"copied {src} -> {dst} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
