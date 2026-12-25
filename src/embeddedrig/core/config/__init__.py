"""Configuration: bench, board, target and API profiles."""

from embeddedrig.core.config.loader import ProfileSet, load_profiles
from embeddedrig.core.config.models import (
    BenchProfile,
    BoardProfile,
    CapabilitySpec,
    InterfaceSpec,
    Resource,
    TargetProfile,
)

__all__ = [
    "BenchProfile",
    "BoardProfile",
    "CapabilitySpec",
    "InterfaceSpec",
    "ProfileSet",
    "Resource",
    "TargetProfile",
    "load_profiles",
]
