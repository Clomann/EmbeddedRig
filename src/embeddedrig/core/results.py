"""Result convention: {ok, summary, data, artifacts, warnings}.

Every front-end-facing operation returns a ``Result``. Bulky data does not go into ``data``;
it is stored elsewhere and referenced from ``artifacts``.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from embeddedrig.core.errors import EmbeddedRigError


class Artifact(BaseModel):
    """A reference to bulky output (log, capture, image) stored outside the result."""

    name: str
    uri: str
    media_type: str | None = None
    size: int | None = None


class Result(BaseModel):
    ok: bool
    summary: str
    data: Any = None
    artifacts: list[Artifact] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: dict[str, Any] | None = None

    @classmethod
    def success(
        cls,
        summary: str,
        data: Any = None,
        *,
        artifacts: list[Artifact] | None = None,
        warnings: list[str] | None = None,
    ) -> Result:
        return cls(
            ok=True,
            summary=summary,
            data=data,
            artifacts=artifacts or [],
            warnings=warnings or [],
        )

    @classmethod
    def failure(cls, err: EmbeddedRigError, *, warnings: list[str] | None = None) -> Result:
        return cls(ok=False, summary=str(err), error=err.to_dict(), warnings=warnings or [])

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
