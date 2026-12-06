"""The controlled physical system: a simulated kiln.

The kiln is what Lantern clients actually control, through the
client: a heat dial, a fuel-flow control, and a door, plus bake
(load) management. Its thermal behaviour is simulated: temperature
moves toward its target with lag, and a bake timer runs while a
bake is in progress.

Maintainer note (ground truth lives here and ONLY here): several
behaviours of this model are intentionally NOT described in the
public documentation. They are inventoried, without parameters, in
protocol/holes.json and docs/knowledge-holes.md, and each is
discoverable by experiment (protocol/probe_holes.py proves it).
Do not document them.
"""

from __future__ import annotations

import threading

AMBIENT_C = 25.0
_SATURATION_C = 310.0     # readout soft-saturates above this (actual)
_GOVERNOR_TRIP_C = 385.0  # governor trips here (actual)
_GOVERNOR_RESET_C = 360.0


def _fuel_effect(flow: float) -> float:
    """Effective heat contribution of a fuel-flow setting.

    UNDOCUMENTED: the response is non-linear — a dead band at low
    flow, a steep band, then diminishing returns at high flow.
    """
    if flow < 8.0:
        return 0.0
    if flow <= 60.0:
        return (flow - 8.0) * 2.6
    return 52.0 * 2.6 + (flow - 60.0) * 0.9


class Kiln:
    def __init__(self, time_scale: float = 1.0):
        self.time_scale = time_scale      # sim-seconds per real second
        self._actual = AMBIENT_C          # true temperature
        self.heat_dial = 0.0              # 0..10 (operator control)
        self.fuel_flow = 0.0              # 0..100 % (operator control)
        self.door_open = False
        self.bake_active = False
        self.bake_elapsed_s = 0.0         # sim-seconds on current bake
        self.load_id: str | None = None
        self._soak = 0.0                  # refractory heat soak 0..1
        self._governor_tripped = False
        self._lock = threading.Lock()

    # The readout is what instruments on the kiln report. UNDOCUMENTED:
    # above a threshold the readout soft-saturates and under-reports
    # the actual temperature. An independent test instrument (the
    # kiln channel's THERMO op) reads actual_temperature directly.
    @property
    def temperature(self) -> float:
        if self._actual <= _SATURATION_C:
            return self._actual
        return _SATURATION_C + (self._actual - _SATURATION_C) * 0.25

    @temperature.setter
    def temperature(self, value: float) -> None:
        self._actual = float(value)

    @property
    def actual_temperature(self) -> float:
        return self._actual

    # -- controls ---------------------------------------------------------
    def set_control(self, control: str, value: float) -> None:
        with self._lock:
            if control == "heat_dial":
                if not 0.0 <= value <= 10.0:
                    raise ValueError("heat_dial out of range 0..10")
                self.heat_dial = float(value)
            elif control == "fuel_flow":
                if not 0.0 <= value <= 100.0:
                    raise ValueError("fuel_flow out of range 0..100")
                self.fuel_flow = float(value)
            else:
                raise ValueError(f"unknown kiln control: {control}")

    def set_door(self, open_: bool) -> dict:
        """Open/close the door. Returns event info for the record."""
        with self._lock:
            was_open = self.door_open
            self.door_open = open_
            info = {"door_open": open_, "changed": was_open != open_}
            if open_ and not was_open and self.bake_active:
                # UNDOCUMENTED: opening the door mid-bake resets the
                # bake timer to zero.
                info["bake_elapsed_before"] = self.bake_elapsed_s
                self.bake_elapsed_s = 0.0
            return info

    def bake(self, action: str, load_id: str | None = None) -> None:
        with self._lock:
            if action == "start":
                if self.door_open:
                    raise ValueError("cannot start a bake with door open")
                self.bake_active = True
                self.bake_elapsed_s = 0.0
                self.load_id = load_id or "load"
                # UNDOCUMENTED: a fresh load quenches the kiln
                # (thermal mass) — temperature drops on load-in.
                self._actual = max(AMBIENT_C, self._actual - 18.0)
            elif action == "stop":
                self.bake_active = False
                self.load_id = None
            else:
                raise ValueError(f"unknown bake action: {action}")

    # -- simulation ---------------------------------------------------------
    def _target(self) -> float:
        # UNDOCUMENTED COUPLING: fuel flow contributes heat in its own
        # right (through the non-linear _fuel_effect curve).
        dial = self.heat_dial * 38.0
        fuel = _fuel_effect(self.fuel_flow)
        if self._governor_tripped:
            # UNDOCUMENTED governor action: fuel cut, dial halved.
            dial *= 0.5
            fuel = 0.0
        target = AMBIENT_C + dial + fuel + self._soak * 25.0
        if self.door_open:
            target = AMBIENT_C + (target - AMBIENT_C) * 0.35
        return target

    def update(self, dt_real_s: float) -> None:
        """Advance the simulation by dt real seconds (scaled)."""
        dt = dt_real_s * self.time_scale
        with self._lock:
            # Governor (UNDOCUMENTED trip point + hysteresis).
            if not self._governor_tripped \
                    and self._actual >= _GOVERNOR_TRIP_C:
                self._governor_tripped = True
            elif self._governor_tripped \
                    and self._actual < _GOVERNOR_RESET_C:
                self._governor_tripped = False
            # Thermal history (UNDOCUMENTED): refractory soak builds
            # while hot and decays slowly; a soaked kiln heats
            # faster and to a higher target than a cold one.
            if self._actual > 200.0:
                self._soak = min(1.0, self._soak + dt * 0.01)
            else:
                self._soak = max(0.0, self._soak - dt * 0.002)
            k = 0.10 if self.door_open else 0.06
            k *= (1.0 + 0.8 * self._soak)
            self._actual += (self._target() - self._actual) \
                * min(1.0, k * dt)
            if self.bake_active:
                self.bake_elapsed_s += dt

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "temperature_c": round(self.temperature, 2),
                "heat_dial": self.heat_dial,
                "fuel_flow": self.fuel_flow,
                "door_open": self.door_open,
                "bake_active": self.bake_active,
                "bake_elapsed_s": round(self.bake_elapsed_s, 1),
                "load_id": self.load_id,
            }
