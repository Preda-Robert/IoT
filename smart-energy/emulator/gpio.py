"""Simulated GPIO outputs of a smart plug: the relay and the status LED.

On a real plug the firmware drives these pins with digitalWrite(); here a pin
is just a stored level (True = HIGH).
"""

from __future__ import annotations


class OutputPin:
    def __init__(self, number: int):
        self.number = number
        self.level = False

    def write(self, level: bool) -> None:
        self.level = bool(level)


class Relay:
    """Switches the socket on and off (active high)."""

    def __init__(self, pin: OutputPin):
        self.pin = pin

    @property
    def is_on(self) -> bool:
        return self.pin.level

    def set(self, on: bool) -> None:
        self.pin.write(on)


class StatusLed:
    """Shows the relay state; wired active low, so LOW lights it."""

    def __init__(self, pin: OutputPin):
        self.pin = pin

    @property
    def is_lit(self) -> bool:
        return not self.pin.level

    def set(self, lit: bool) -> None:
        self.pin.write(not lit)
