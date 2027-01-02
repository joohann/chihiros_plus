"""When the water is too cold, too warm or unmeasured (no Home Assistant import).

These are the user's own limits. The heater knows nothing about them, and they
never switch it off: they only warn.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

LOWEST = 10.0
HIGHEST = 40.0
SILENT_MINUTES = 30
# A warning ends this far back inside the limit, so a value that hovers around
# the limit does not warn over and over.
MARGIN = 0.2


@dataclass(frozen=True, slots=True)
class Limits:
    """Warn below ``low``, above ``high`` and, when asked, without readings."""

    low: float
    high: float
    silent: bool = True

    def __post_init__(self) -> None:
        if not LOWEST <= self.low < self.high <= HIGHEST:
            raise ValueError("the limits must lie in order between 10 and 40 °C")

    @classmethod
    def load(cls, stored: object) -> Limits | None:
        """From the saved options; None when off or unusable."""
        try:
            return cls(float(stored["low"]), float(stored["high"]), bool(stored["silent"]))
        except (KeyError, TypeError, ValueError):
            return None

    def as_dict(self) -> dict[str, float | bool]:
        return asdict(self)

    def check(
        self, temperature: float | None, silent_for: float, before: frozenset[str]
    ) -> frozenset[str]:
        """The warnings that apply now.

        ``temperature`` is None when there is no current reading: what was
        wrong then stays so until a new reading says otherwise.
        """
        found = set()
        if temperature is None:
            found |= before & {"cold", "warm"}
        else:
            if temperature < self.low + (MARGIN if "cold" in before else 0):
                found.add("cold")
            if temperature > self.high - (MARGIN if "warm" in before else 0):
                found.add("warm")
        if self.silent and silent_for >= SILENT_MINUTES * 60:
            found.add("silent")
        return frozenset(found)
