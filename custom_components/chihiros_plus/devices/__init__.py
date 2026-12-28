"""Chihiros device abstraction layer.

Importing this package registers all known models. Pure data + a small
registry — no Home Assistant, no BLE.
"""
from __future__ import annotations

from .base import (
    KIND_HEATER,
    KIND_LIGHT,
    ChihirosModel,
    all_models,
    get_model,
    model_for_name,
)
from .chihiros_heater import HEATER, HEATER_PRO
from .chihiros_wrgb_ii_pro import WRGB_II_PRO
from .chihiros_wrgb_ii_slim import WRGB_II_SLIM

__all__ = [
    "HEATER",
    "HEATER_PRO",
    "KIND_HEATER",
    "KIND_LIGHT",
    "WRGB_II_PRO",
    "WRGB_II_SLIM",
    "ChihirosModel",
    "all_models",
    "get_model",
    "model_for_name",
]
