"""Run a measurement sequence: several sessions one after another, each of fixed duration.

The web server must already be running (scripts/run_web.py). Each step is one
Start with its own settings and a duration_s, so the server itself stops the
step, even if this script is interrupted. Example:

    python scripts/run_sequence.py configs/sequences/gain_sweep.yaml

A sequence file has optional `notes`, `defaults`, `pause_s` and
`confirm_each_step`, and a list of `steps`. A step value given as a list
(for example tx_gain_db: [-5, -10, -15]) expands into one step per value.
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml

STEP_KEYS = {
    "label", "mode", "transmit_enabled", "center_frequency_hz", "sample_rate_hz", "rx_gain_db",
    "tx_gain_db", "tone_frequency_hz", "sps", "data_bits", "users", "gap_us", "update_period_s",
    "duration_s", "notes",
}
POLL_S = 1.0


def expand(sequence: dict[str, Any]) -> list[dict[str, Any]]:
    """Flat list of steps with defaults applied and list values expanded."""
    defaults = dict(sequence.get("defaults") or {})
    steps = []
    for number, raw in enumerate(sequence.get("steps") or [], start=1):
        step = {**defaults, **raw}
        unknown = set(step) - STEP_KEYS
        if unknown:
            raise ValueError(f"step {number}: unknown setting(s) {sorted(unknown)}")
        swept = [key for key, value in step.items() if isinstance(value, list)]
        if len(swept) > 1:
            raise ValueError(f"step {number}: only one setting can be a list, got {swept}")
        values = step[swept[0]] if swept else [None]
        for value in values:
            item = dict(step)
            if swept:
                item[swept[0]] = value
            duration = item.get("duration_s")
            if not isinstance(duration, (int, float)) or duration <= 0:
                raise ValueError(f"step {number}: needs duration_s > 0")
            item.setdefault("label", f"step {number}")
            if swept:
                item["label"] = f"{item['label']}, {swept[0]}={value}"
            steps.append(item)
    if not steps:
        raise ValueError("the sequence has no steps")
    return steps


def requests_for(sequence: dict[str, Any], steps: list[dict[str, Any]], stamp: str) -> list[dict]:
    """The /api/start body of every step, with the notes saved in its session log."""
    common = str(sequence.get("notes") or "").strip()
    bodies = []
    for index, step in enumerate(steps, start=1):
        body = {key: value for key, value in step.items() if key not in ("label", "notes")}
        parts = [f"sequence {stamp} step {index}/{len(steps)}: {step['label']}", common,
                 str(step.get("notes") or "").strip()]
        body["notes"] = " | ".join(part for part in parts if part)
        bodies.append(body)
    return bodies


class Server:
    """The three API calls the sequence needs."""

    def __init__(self, url: str) -> None:
        self.url = url.rstrip("/")

    def _call(self, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            self.url + path, data=data, method="GET" if body is None else "POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            try:
                detail = json.loads(detail).get("detail", detail)
            except ValueError:
                pass
            raise RuntimeError(f"{path}: {detail}") from None

    def status(self) -> dict:
        return self._call("/api/status")

    def start(self, body: dict) -> dict:
        return self._call("/api/start", body)

    def stop(self) -> dict:
        return self._call("/api/stop", {})


def run(server, steps, bodies, done, pause_s=2.0, confirm=False, ask=input, say=print,
        sleep=time.sleep) -> None:
    """Run the steps in order, appending one summary row per started step to done."""
    for index, (step, body) in enumerate(zip(steps, bodies), start=1):
        if confirm:
            ask(f"Step {index}/{len(steps)} ({step['label']}): press Enter to start, Ctrl+C to end ")
        elif index > 1 and pause_s > 0:
            sleep(pause_s)
        status = server.start(body)
        session = status.get("session_id")
        if status.get("ends_at") is None:
            server.stop()  # an older server ignores duration_s and would never stop
            raise RuntimeError("the server did not accept duration_s: restart run_web.py")
        row = {"step": index, "label": step["label"], "request": body, "session_id": session,
               "session_log": status.get("session_log"), "started": time.time()}
        done.append(row)
        say(f"[{index}/{len(steps)}] {step['label']}: running {body['duration_s']:g} s, session {session}")
        while True:
            sleep(POLL_S)
            status = server.status()
            # "stopping" is brief: wait for idle, or the next Start is refused.
            if status.get("session_id") != session or status.get("state") in ("idle", "error"):
                break
        row["state"] = status.get("state")
        row["ended"] = time.time()
        if status.get("state") == "error":
            raise RuntimeError(f"step {index} failed: {status.get('error')}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sequence", type=Path, help="sequence YAML file")
    parser.add_argument("--server", default="http://127.0.0.1:8000")
    parser.add_argument("--log-dir", type=Path, default=Path("data/logs"))
    parser.add_argument("--yes", action="store_true", help="start without asking for Enter first")
    parser.add_argument("--notes", help="notes for every session, in place of the file's notes")
    args = parser.parse_args()

    sequence = yaml.safe_load(args.sequence.read_text(encoding="utf-8")) or {}
    if args.notes:
        sequence["notes"] = args.notes
    steps = expand(sequence)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bodies = requests_for(sequence, steps, stamp)
    pause_s = float(sequence.get("pause_s", 2))
    confirm = bool(sequence.get("confirm_each_step", False))

    total = sum(body["duration_s"] for body in bodies) + pause_s * (len(bodies) - 1)
    print(f"Sequence {args.sequence.name}: {len(steps)} steps, about {total / 60:.1f} min")
    for index, (step, body) in enumerate(zip(steps, bodies), start=1):
        tx = "TX off" if body.get("transmit_enabled") is False else f"TX {body.get('tx_gain_db', 'config')} dB"
        print(f"  {index:2d}. {step['label']:<40} {body.get('mode', 'config mode'):<12} {tx:<14} {body['duration_s']:g} s")

    server = Server(args.server)
    state = server.status().get("state")
    if state != "idle":
        print(f"The server is {state}; stop the running session first.")
        return 1
    if not args.yes and not confirm:
        input("Press Enter to start the sequence, Ctrl+C to cancel ")

    done: list[dict] = []
    try:
        run(server, steps, bodies, done, pause_s=pause_s, confirm=confirm,
                   say=lambda text: print(text, flush=True))
        result = "completed"
    except KeyboardInterrupt:
        result = "interrupted"
        print("\nInterrupted: stopping the running step.")
        try:
            if server.status().get("state") == "running":
                server.stop()
        except RuntimeError as exc:
            print(f"Stop failed: {exc}")
    except RuntimeError as exc:
        result = "failed"
        print(f"Sequence failed: {exc}")

    args.log_dir.mkdir(parents=True, exist_ok=True)
    summary = args.log_dir / f"sequence_{stamp}.json"
    summary.write_text(json.dumps({
        "sequence_file": str(args.sequence), "stamp": stamp, "result": result,
        "notes": sequence.get("notes"), "steps": done,
    }, indent=2), encoding="utf-8")
    print(f"Sequence {result}: {len(done)} of {len(steps)} steps started. Summary: {summary}")
    return 0 if result == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
