#!/usr/bin/env python3
"""Sandbox entrypoint for Senja Forex Carry (predicted-forex-week-01).

The grader runs this offline, twice, from a working directory that
is not the repository. Its only job: copy PREDICTED.json - the
bind-by-receipt file naming the fresh predicted.gg agent this entry
raced with - byte for byte to /output/PREDICTED.json. The copy must
be identical on both runs, so the bytes move across untouched: no
reformatting, no timestamps, no re-serialising. The live forex bot
itself is bot.py, which runs outside the sandbox on predicted.gg.
"""

import hashlib
import json
import os
import sys
from pathlib import Path

OUTPUT_FILE = Path("/output/PREDICTED.json")


def bind_bytes():
    """PREDICTED.json beside this file, else at the sandbox mount /bot."""
    for candidate in (Path(__file__).resolve().parent / "PREDICTED.json",
                      Path("/bot/PREDICTED.json")):
        try:
            return candidate.read_bytes()
        except OSError:
            continue
    raise SystemExit("PREDICTED.json not found beside main.py or /bot")


def check_shape(payload):
    """Fail loudly here rather than ship a bind file the scorer rejects."""
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as err:
        raise SystemExit(f"PREDICTED.json is not valid JSON: {err}")
    if not isinstance(parsed, dict):
        raise SystemExit("PREDICTED.json must hold a JSON object")
    for field in ("handle", "order", "receipt"):
        if not parsed.get(field):
            raise SystemExit(f"PREDICTED.json is missing {field!r}")
    return parsed["handle"]


def main():
    payload = bind_bytes()
    handle = check_shape(payload)
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    # Write fresh bytes rather than copying file modes: the source
    # mount is read-only and a copied mode could leave the output
    # unreadable for the grader, which reads /output as another user.
    with open(OUTPUT_FILE, "wb") as sink:
        sink.write(payload)
    os.chmod(OUTPUT_FILE, 0o644)
    digest = hashlib.sha256(payload).hexdigest()
    print(f"copied PREDICTED.json for {handle} ({len(payload)} bytes, "
          f"sha256 {digest}) to {OUTPUT_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
