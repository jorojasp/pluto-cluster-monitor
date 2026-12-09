"""Measurement sequences: step expansion, notes and the run loop against a fake server."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_sequence as rs  # noqa: E402


def test_a_list_value_expands_into_one_step_per_value() -> None:
    sequence = {"defaults": {"mode": "OFDM-16QAM"}, "steps": [
        {"label": "floor", "transmit_enabled": False, "duration_s": 30},
        {"label": "sweep", "tx_gain_db": [-5, -10], "duration_s": 60},
    ]}
    steps = rs.expand(sequence)
    assert [s["label"] for s in steps] == ["floor", "sweep, tx_gain_db=-5", "sweep, tx_gain_db=-10"]
    assert all(s["mode"] == "OFDM-16QAM" for s in steps)
    assert [s.get("tx_gain_db") for s in steps] == [None, -5, -10]


@pytest.mark.parametrize("step", [
    {"duration_s": 0},
    {"tx_gain_db": -5},
    {"duration_s": 10, "tx_gain_db": [-5], "mode": ["QPSK"]},
    {"duration_s": 10, "tx_gian_db": -5},
])
def test_invalid_steps_are_rejected(step: dict) -> None:
    with pytest.raises(ValueError):
        rs.expand({"steps": [step]})


def test_every_session_gets_the_sequence_and_step_in_its_notes() -> None:
    sequence = {"notes": "RX 40 cm", "steps": [{"label": "a", "duration_s": 5, "notes": "door open"}]}
    (body,) = rs.requests_for(sequence, rs.expand(sequence), "20261209-1")
    assert body == {"duration_s": 5, "notes": "sequence 20261209-1 step 1/1: a | RX 40 cm | door open"}


class FakeServer:
    """Each session runs for `polls` status calls, then passes through stopping to idle."""

    def __init__(self, polls: int = 2, fail_at: int | None = None, old: bool = False) -> None:
        self.polls, self.fail_at, self.old = polls, fail_at, old
        self.started: list[dict] = []
        self.state, self.left, self.stopped = "idle", 0, 0

    def start(self, body: dict) -> dict:
        assert self.state == "idle", "a step started before the previous one ended"
        self.started.append(body)
        self.state, self.left = "running", self.polls
        return self._report()

    def status(self) -> dict:
        if self.state == "stopping":
            self.state = "idle"
        elif self.state == "running":
            self.left -= 1
            if self.fail_at == len(self.started):
                self.state = "error"
            elif self.left < 0:
                self.state = "stopping"
        return self._report()

    def _report(self) -> dict:
        ends_at = None if self.old else (1.0 if self.state == "running" else None)
        return {"state": self.state, "session_id": f"s{len(self.started)}", "error": "radio lost",
                "ends_at": ends_at}

    def stop(self) -> dict:
        self.stopped += 1
        self.state = "idle"
        return self.status()


def _steps(n: int) -> tuple[list, list]:
    steps = rs.expand({"steps": [{"label": "x", "duration_s": 1, "tx_gain_db": list(range(n))}]})
    return steps, rs.requests_for({}, steps, "t")


def test_steps_run_in_order_and_wait_for_idle() -> None:
    server, done = FakeServer(), []
    steps, bodies = _steps(3)
    rs.run(server, steps, bodies, done, say=lambda _: None, sleep=lambda _: None)
    assert [b["tx_gain_db"] for b in server.started] == [0, 1, 2]
    assert [row["session_id"] for row in done] == ["s1", "s2", "s3"]
    assert all(row["state"] == "idle" for row in done)


def test_a_failed_step_ends_the_sequence() -> None:
    server, done = FakeServer(fail_at=2), []
    steps, bodies = _steps(3)
    with pytest.raises(RuntimeError, match="step 2 failed: radio lost"):
        rs.run(server, steps, bodies, done, say=lambda _: None, sleep=lambda _: None)
    assert len(server.started) == 2 and len(done) == 2


def test_a_server_without_duration_support_is_stopped_at_once() -> None:
    server, done = FakeServer(old=True), []
    steps, bodies = _steps(2)
    with pytest.raises(RuntimeError, match="restart run_web.py"):
        rs.run(server, steps, bodies, done, say=lambda _: None, sleep=lambda _: None)
    assert server.stopped == 1 and len(server.started) == 1


def test_confirm_mode_asks_before_every_step() -> None:
    server, done, asked = FakeServer(), [], []
    steps, bodies = _steps(2)
    rs.run(server, steps, bodies, done, confirm=True, ask=asked.append,
           say=lambda _: None, sleep=lambda _: None)
    assert len(asked) == 2 and len(server.started) == 2


def test_example_sequences_are_valid() -> None:
    import yaml
    for path in (Path(__file__).resolve().parents[1] / "configs" / "sequences").glob("*.yaml"):
        sequence = yaml.safe_load(path.read_text(encoding="utf-8"))
        bodies = rs.requests_for(sequence, rs.expand(sequence), "t")
        assert bodies[0]["transmit_enabled"] is False, f"{path.name} must start with the TX-off floor"
