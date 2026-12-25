"""Target and target registry."""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Any

from embeddedrig.core.config.loader import ProfileSet
from embeddedrig.core.config.models import BenchProfile, BoardProfile, Resource, TargetProfile
from embeddedrig.core.errors import UnknownTarget
from embeddedrig.device.api.operations import ApiSpec


@dataclass
class Target:
    profile: TargetProfile
    bench: BenchProfile | None
    board: BoardProfile | None
    api: ApiSpec | None
    problems: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.profile.target

    def resource(self, ref: str) -> tuple[str, Resource | None]:
        """Resolve a resource reference (alias or bench name) to (bench name, resource)."""
        name = self.profile.resource_name(ref)
        res = self.bench.resources.get(name) if self.bench else None
        return name, res

    def summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.profile.description,
            "board": self.profile.board,
            "bench": self.profile.bench,
            "api": self.profile.api,
            "problems": len(self.problems),
        }


class TargetRegistry:
    def __init__(self, profiles: ProfileSet) -> None:
        self._profiles = profiles

    def names(self) -> list[str]:
        return sorted(self._profiles.targets)

    def get(self, name: str) -> Target:
        ps = self._profiles
        profile = ps.targets.get(name)
        if profile is None:
            close = difflib.get_close_matches(name, self.names(), n=3)
            hint = f" (did you mean {', '.join(close)}?)" if close else ""
            raise UnknownTarget(f"unknown target '{name}'{hint}", available=self.names())
        return Target(
            profile=profile,
            bench=ps.benches.get(profile.bench),
            board=ps.boards.get(profile.board),
            api=ps.apis.get(profile.api) if profile.api else None,
            problems=list(ps.target_problems.get(name, [])),
        )
