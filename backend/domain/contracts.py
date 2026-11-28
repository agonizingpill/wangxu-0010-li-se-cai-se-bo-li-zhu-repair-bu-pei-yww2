"""Validate archived beads, permission ledgers and dry mock color observations."""
from datetime import date
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

Code = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9-]{2,35}$")]
Channel = Annotated[int, Field(ge=0, le=255)]
RGB = tuple[Channel, Channel, Channel]


class Medium(StrEnum):
    CLEAR = "clear-film"
    NEUTRAL = "neutral-bed"


class LockState(StrEnum):
    LOCKED = "locked"
    WITHDRAWN = "withdrawn"
    WITNESSED = "witnessed"


class ObjectIn(BaseModel):
    code: Code
    object_name: str = Field(min_length=3, max_length=90)
    owner_ledger: Code
    repair_permitted: bool
    received_on: date


class SocketIn(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    code: Code
    mount_position: str = Field(min_length=2, max_length=75)
    bore_mm: float = Field(ge=1, le=32)
    seat_depth_mm: float = Field(ge=0.5, le=25)
    target_rgb: RGB


class BeadIn(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    code: Code
    archive_lot: Code
    provenance_note: str = Field(min_length=8, max_length=280)
    diameter_mm: float = Field(ge=1, le=35)
    thickness_mm: float = Field(ge=0.5, le=30)
    dry_rgb: RGB
    reflection_pct: float = Field(ge=0, le=100)


class SampleIn(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    code: Code
    panel: Code
    medium: Medium
    dry_rgb: RGB
    cured_rgb: RGB
    reflection_pct: float = Field(ge=0, le=100)


class MatchIn(BaseModel):
    medium: Medium


class BeadLockIn(BaseModel):
    bead_code: Code
    job_id: int = Field(gt=0)


class PairSeatIn(BaseModel):
    socket: Code
    bead_code: Code
    job_id: int = Field(gt=0)


class PairLockIn(BaseModel):
    idempotency_key: Annotated[str, Field(min_length=8, max_length=80, pattern=r"^[A-Za-z][A-Za-z0-9_-]*$")]
    seats: Annotated[tuple[PairSeatIn, PairSeatIn], Field(min_length=2, max_length=2)]

    @model_validator(mode="after")
    def distinct_seats(self):
        if self.seats[0].socket == self.seats[1].socket or \
                self.seats[0].bead_code == self.seats[1].bead_code:
            raise ValueError("A pair order needs two different holes and two different spare beads")
        return self


class WithdrawalIn(BaseModel):
    note: str = Field(min_length=5, max_length=280)


class WitnessIn(BaseModel):
    bead_code: Code
    observed_rgb: RGB
    note: str = Field(min_length=8, max_length=280)
