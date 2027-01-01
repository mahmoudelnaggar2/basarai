from datetime import datetime
from typing import Annotated, Optional

from pydantic import AfterValidator, BaseModel


def _validate_brand_name(v: str) -> str:
    v = v.strip()
    if len(v) < 2 or len(v) > 120:
        raise ValueError("Brand name must be between 2 and 120 characters")
    return v


# The rules for a Brand's name, for the web and for Agents.
BrandName = Annotated[str, AfterValidator(_validate_brand_name)]


class CreateBrandRequest(BaseModel):
    name: BrandName


class UpdateBrandRequest(BaseModel):
    name: BrandName


class BrandResponse(BaseModel):
    id: str
    name: str
    logo_url: Optional[str] = None
    kit_status: str = "not_started"
    created_at: datetime
    updated_at: datetime


class BrandListItem(BaseModel):
    id: str
    name: str
    logo_url: Optional[str] = None
    kit_status: str = "not_started"
    created_at: datetime


class DeleteBrandRequest(BaseModel):
    confirm_name: str


class LogoUploadResponse(BaseModel):
    logo_url: str
