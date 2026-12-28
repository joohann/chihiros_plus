"""Chihiros heaters: read-only, beta.

DYHET is the Heater Pro. DYH1T is reported to speak the same protocol; which
product it is has not been confirmed, so it gets the neutral name.
"""
from __future__ import annotations

from .base import KIND_HEATER, ChihirosModel, register


def _heater(key: str, name: str, prefix: str) -> ChihirosModel:
    return register(
        ChihirosModel(
            key=key,
            name=name,
            channels=(),
            supports_rgb=False,
            supports_white=False,
            supports_moonlight=False,
            name_prefixes=(prefix,),
            kind=KIND_HEATER,
        )
    )


HEATER_PRO = _heater("heater_pro", "Heater Pro", "DYHET")
HEATER = _heater("heater", "Heater", "DYH1T")
