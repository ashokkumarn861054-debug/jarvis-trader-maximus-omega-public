"""What every request has in common."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class Body(BaseModel):
    """A request. An unknown field is refused, so a misspelled stop-loss is not left out in silence."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
