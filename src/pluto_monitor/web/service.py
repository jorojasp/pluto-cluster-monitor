from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from pluto_monitor.config.loader import load_config
from pluto_monitor.config.runtime import apply_overrides, duration_of, split_overrides
from pluto_monitor.hardware.discovery import resolve_topology, validate_required_radios
from pluto_monitor.hardware.factory import close_receivers
from pluto_monitor.hardware.receiver import PlutoReceiver
from pluto_monitor.hardware.transmitter import PlutoTransmitter
from pluto_monitor.services.acquisition import (
    REPORTED,
    REPORTED_LISTS,
    AcquisitionResult,
    acquire_once,
    with_users,
)
from pluto_monitor.services.iq_recorder import recorder_from_config
from pluto_monitor.services.local_radios import build_receivers, build_transmitter
from pluto_monitor.services.session_log import SessionLog

class ServiceStateError(RuntimeError):
    """Raised when an operation is invalid for the service's current state."""


@dataclass
class ServiceStatus:
    state: str  # "idle" | "starting" | "running" | "stopping" | "error"
    mode: Optional[str] = None
    error: Optional[str] = None
    connected_radios: list[str] = field(default_factory=list)
    groups: dict[str, list[str]] = field(default_factory=dict)


def _safe_float(value: Any) -> Optional[float]:
    """Convert to a JSON-safe float, turning NaN/inf/garbage into None.

    Plain json/WebSocket serialization would otherwise emit a literal
    `NaN`, which is not valid JSON and breaks `JSON.parse` in the browser.
    """
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed != parsed:  # NaN
        return None
    if parsed in (float("inf"), float("-inf")):
        return None
    return parsed


def _result_to_json(
    result: AcquisitionResult,
    radio_labels: dict[str, str],
) -> dict[str, Any]:
    groups: dict[str, Any] = {}

    for group_name, power_map in result.group_powers.items():
        snr_map = result.group_snrs.get(group_name, {})
        summary = result.group_summaries.get(group_name)

        details = result.group_metrics.get(group_name, {})
        radios = []
        for radio_uri, power_db in power_map.items():
            extra = details.get(radio_uri, {})
            radios.append(
                {
                    "uri": radio_uri,
                    "serial": radio_labels.get(radio_uri),
                    "power_db": _safe_float(power_db),
                    "snr_db": _safe_float(snr_map.get(radio_uri)),
                    **{
                        key: _safe_float(extra.get(key))
                        for key in REPORTED
                        if key not in ("power_db", "snr_db")
                    },
                    **{key: extra[key] for key in REPORTED_LISTS if key in extra},
                    "is_strongest": bool(
                        summary is not None and radio_uri == summary.strongest_label
                    ),
                    "is_weakest": bool(
                        summary is not None and radio_uri == summary.weakest_label
                    ),
                }
            )

        groups[group_name] = {
            "radios": radios,
            "mean_power_db": _safe_float(result.group_mean_power_db.get(group_name)),
            "mean_noise_db": _safe_float(result.group_mean_noise_db.get(group_name)),
            "strongest_label": summary.strongest_label if summary else None,
            "strongest_db": _safe_float(summary.strongest_db) if summary else None,
            "weakest_label": summary.weakest_label if summary else None,
            "weakest_db": _safe_float(summary.weakest_db) if summary else None,
        }

    return {
        "timestamp": result.timestamp,
        "strongest_group": result.strongest_group,
        "groups": groups,
    }


class AcquisitionService:
    """Owns the lifecycle of locally-connected Pluto hardware.

    This mirrors `pluto_monitor.app.run_continuous`, but instead of
    printing to stdout and blocking forever, it runs the acquisition loop
    on a background thread and keeps the latest result in memory so a web
    layer can poll/broadcast it. All hardware I/O happens on that single
    thread so pyadi-iio's blocking calls never block the asyncio event
    loop used by FastAPI/uvicorn.
    """

    def __init__(self, config_path: str = "configs/default.yaml") -> None:
        self._config_path = config_path
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        self._state = "idle"
        self._error: Optional[str] = None

        self._config: dict[str, Any] = {}
        self._receivers: dict[str, PlutoReceiver] = {}
        self._transmitter: Optional[PlutoTransmitter] = None
        self._resolved_groups: dict[str, list[str]] = {}
        self._radio_labels: dict[str, str] = {}

        self._mode: Optional[str] = None
        self._latest_result: Optional[AcquisitionResult] = None
        self._recorder = None
        self._session: Optional[SessionLog] = None
        self._sequence = 0
        self._ends_at: Optional[float] = None  # wall-clock time of the automatic stop

    # ---- config -------------------------------------------------------

    def load_base_config(self) -> dict[str, Any]:
        return load_config(self._config_path)

    # ---- provider interface used by the web server ----------------------

    def open(self) -> None:
        self.load_base_config()  # fail at startup, not on the first Start

    def close(self) -> None:
        if self.get_status().state in ("running", "error"):
            self.stop()

    def load_config(self) -> dict[str, Any]:
        config = self.load_base_config()
        return {"app": config["app"], "rf": config["rf"]}

    def status(self) -> dict[str, Any]:
        status = asdict(self.get_status())
        with self._lock:
            status["tx"] = {"state": "running" if self._transmitter else "idle"}
            session = self._session
            app = self._config.get("app", {}) if session else {}
            ends_at = self._ends_at if self._state == "running" else None
        status["session_id"] = session.session_id if session else None
        status["session_log"] = session.path if session else None
        status["notes"] = app.get("notes")
        status["ends_at"] = ends_at
        return status

    def metrics(self) -> Optional[dict[str, Any]]:
        return self.get_snapshot()

    @property
    def state(self) -> str:
        return self.get_status().state

    # ---- status / data for the API -------------------------------------

    def get_status(self) -> ServiceStatus:
        with self._lock:
            return ServiceStatus(
                state=self._state,
                mode=self._mode,
                error=self._error,
                connected_radios=list(self._receivers),
                groups={k: list(v) for k, v in self._resolved_groups.items()},
            )

    def get_snapshot(self) -> Optional[dict[str, Any]]:
        with self._lock:
            if self._latest_result is None:
                return None
            return {
                "session_id": self._session.session_id if self._session else None,
                **_result_to_json(self._latest_result, dict(self._radio_labels)),
            }

    # ---- lifecycle ------------------------------------------------------

    def start(self, overrides: dict[str, Any]) -> None:
        with self._lock:
            if self._state in ("starting", "running", "stopping"):
                raise ServiceStateError(f"Service already {self._state}")
            self._state = "starting"
            self._error = None

        try:
            app, rf = split_overrides(overrides)
            config = apply_overrides(self.load_base_config(), app, rf)
            validate_required_radios(config)
            resolved = resolve_topology(config)
            self._recorder = recorder_from_config(config)
            self._start_session(config)

            # Store each resource as soon as it exists, so a later failure
            # always closes it and never leaves the transmitter on.
            self._receivers, resolved_groups = build_receivers(config, resolved)
            self._transmitter = build_transmitter(config, resolved)

            with self._lock:
                self._config = config
                self._resolved_groups = resolved_groups
                self._radio_labels = {
                    uri: serial for serial, uri in resolved.serial_to_uri.items()
                }
                self._mode = str(config["app"]["mode"])
                self._latest_result = None
                duration = duration_of(config["app"])
                self._ends_at = time.time() + duration if duration else None
                self._state = "running"

            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop, name="pluto-acquisition", daemon=True
            )
            self._thread.start()

        except Exception as exc:
            self._cleanup_hardware()
            with self._lock:
                self._end_session("start_failed")
                self._state = "error"
                self._error = str(exc)
            raise

    def _start_session(self, config: dict[str, Any]) -> None:
        session = SessionLog(config.get("runtime", {}).get("log_dir", "data/logs"))
        session.start(config["app"], config["rf"], clusters=config.get("clusters"))
        with self._lock:
            self._session = session
            self._sequence = 0

    def _end_session(self, reason: str) -> None:
        if self._session is not None:
            self._session.end(reason)

    def stop(self) -> None:
        with self._lock:
            if self._state not in ("running", "error"):
                raise ServiceStateError(
                    f"Service is not running (state={self._state})"
                )
            self._state = "stopping"

        self._stop_event.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=5.0)

        self._cleanup_hardware()

        with self._lock:
            self._end_session("stopped")
            self._state = "idle"
            self._error = None
            self._thread = None
            self._mode = None
            self._latest_result = None
            self._ends_at = None

    def _finish(self, reason: str) -> None:
        """Stop from the acquisition thread itself when the duration is over."""
        with self._lock:
            if self._state != "running":
                return  # a Stop from the user is already in progress
            self._state = "stopping"
        self._cleanup_hardware()
        with self._lock:
            self._end_session(reason)
            self._state = "idle"
            self._error = None
            self._thread = None
            self._mode = None
            self._latest_result = None
            self._ends_at = None

    def _cleanup_hardware(self) -> None:
        with self._lock:
            receivers = self._receivers
            transmitter = self._transmitter
            self._receivers = {}
            self._transmitter = None

        # Stop radiating first, whatever happens with the receivers.
        if transmitter is not None:
            try:
                transmitter.close()
            except Exception as exc:
                print(f"Warning while closing transmitter: {exc}")
        close_receivers(receivers)

    def _run_loop(self) -> None:
        with self._lock:
            config = self._config
            resolved_groups = dict(self._resolved_groups)
            receivers = dict(self._receivers)
            mode = self._mode

        acquisition_groups = with_users(
            resolved_groups, config.get("clusters", {}).get("groups")
        )
        update_period_s = float(config["app"]["update_period_s"])
        duration = duration_of(config["app"])
        deadline = time.monotonic() + duration if duration else None

        while not self._stop_event.is_set():
            t0 = time.monotonic()
            if deadline is not None and t0 >= deadline:
                self._finish("duration_reached")
                return
            try:
                result = acquire_once(
                    groups=acquisition_groups,
                    receivers=receivers,
                    mode=mode,
                    rf_config=config["rf"],
                    iq_sink=self._recorder,
                )
            except Exception as exc:  # keep the thread from dying silently
                with self._lock:
                    self._state = "error"
                    self._error = str(exc)
                self._cleanup_hardware()  # never keep transmitting unattended
                with self._lock:
                    self._end_session("acquisition_error")
                return

            with self._lock:
                self._latest_result = result
                self._sequence += 1
                if self._session is not None:
                    self._session.record({
                        "type": "local_metrics",
                        "session_id": self._session.session_id,
                        "sequence": self._sequence,
                        "mode": mode,
                        **_result_to_json(result, dict(self._radio_labels)),
                    })

            wait = update_period_s - (time.monotonic() - t0)
            if deadline is not None:
                wait = min(wait, deadline - time.monotonic())
            self._stop_event.wait(max(0.0, wait))
