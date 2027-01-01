import re
from datetime import datetime
from enum import Enum
from typing import Annotated

from pydantic import AfterValidator, BaseModel

from app.services.kit_summary import KitStatusEnum


class ToneEnum(str, Enum):
    formal = "formal"
    casual = "casual"
    playful = "playful"
    professional = "professional"
    friendly = "friendly"


def _validate_tagline(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    if len(v) > 160:
        raise ValueError("Tagline must be 160 characters or less")
    return v


def _validate_audience(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    if len(v) < 2:
        raise ValueError("Audience must be at least 2 characters")
    if len(v) > 500:
        raise ValueError("Audience must be 500 characters or less")
    return v


def _validate_colors(v: list[str]) -> list[str]:
    if len(v) > 3:
        raise ValueError("At most 3 colors are allowed")
    result = []
    for item in v:
        if not re.match(r"^#[0-9A-Fa-f]{6}$", item):
            raise ValueError(f"Invalid hex color: {item}. Write colors like #1A2B3C")
        result.append(item.upper())
    return result


def _validate_avoid_words(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    if len(v) > 500:
        raise ValueError("Avoid words must be 500 characters or less")
    return v


# The rules for each answer, for the web and for Agents.
Tagline = Annotated[str | None, AfterValidator(_validate_tagline)]
Audience = Annotated[str | None, AfterValidator(_validate_audience)]
Colors = Annotated[list[str], AfterValidator(_validate_colors)]
AvoidWords = Annotated[str | None, AfterValidator(_validate_avoid_words)]


class KitAnswers(BaseModel):
    tagline: Tagline = None
    tone: ToneEnum | None = None
    audience: Audience = None
    colors: Colors = []
    avoid_words: AvoidWords = None


class UpsertKitRequest(BaseModel):
    answers: KitAnswers


class KitResponse(BaseModel):
    brand_id: str
    brand_name: str
    answers: KitAnswers
    summary: str | None = None
    status: KitStatusEnum
    completed_at: datetime | None = None
    updated_at: datetime | None = None
