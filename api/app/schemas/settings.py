"""Pydantic schemas for Slice 4 outlets and menu item economics settings."""

from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, Field

from app.schemas.common import (
    HalalStatus,
    MenuItemUnit,
    PosProvider,
    SchoolGroup,
    SisaCamelModel,
    WeekendPattern,
)


# --- Outlet Schemas ---
class OutletLocation(SisaCamelModel):
    """Outlet coordinates and weather grid identifier."""

    lat: float
    lon: float
    weather_grid_id: str


class OperatingHours(SisaCamelModel):
    """Outlet opening/closing schedule in MYT."""

    open_hour: int = Field(ge=0, le=23)
    close_hour: int = Field(ge=0, le=23)
    is_24h: bool = Field(
        default=False,
        validation_alias=AliasChoices("is24H", "is24h", "is_24h"),
        serialization_alias="is24H",
    )


class Outlet(SisaCamelModel):
    """Outlet document matching web/src/types/domain.ts."""

    outlet_id: str
    chain_id: str
    code: str
    name: str
    state: str
    weekend_pattern: WeekendPattern
    school_group: SchoolGroup
    timezone: Literal["Asia/Kuala_Lumpur"] = "Asia/Kuala_Lumpur"
    business_day_cutoff_hour: Literal[0, 4] = 0
    halal_status: HalalStatus = "halal_certified"
    operating_hours: OperatingHours
    location: OutletLocation | None = None
    stations: list[str] = Field(default_factory=list)
    pos_provider: PosProvider = "storehub"
    is_active: bool = True
    created_at: str | None = None
    updated_at: str


class OutletCreateRequest(SisaCamelModel):
    """Payload for POST /v1/outlets."""

    outlet_id: str | None = None
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=120)
    state: str = Field(min_length=1, max_length=64)
    weekend_pattern: WeekendPattern = "SAT_SUN"
    school_group: SchoolGroup = "B"
    timezone: Literal["Asia/Kuala_Lumpur"] = "Asia/Kuala_Lumpur"
    business_day_cutoff_hour: Literal[0, 4] = 0
    halal_status: HalalStatus = "halal_certified"
    operating_hours: OperatingHours = Field(
        default_factory=lambda: OperatingHours(open_hour=7, close_hour=22, is_24h=False)
    )
    location: OutletLocation | None = None
    stations: list[str] = Field(default_factory=lambda: ["Pastry", "Coffee"])
    pos_provider: PosProvider = "storehub"
    is_active: bool = True


class OutletPatchRequest(SisaCamelModel):
    """Partial update payload for PATCH /v1/outlets/{outletId}."""

    code: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    state: str | None = Field(default=None, min_length=1, max_length=64)
    weekend_pattern: WeekendPattern | None = None
    school_group: SchoolGroup | None = None
    business_day_cutoff_hour: Literal[0, 4] | None = None
    halal_status: HalalStatus | None = None
    operating_hours: OperatingHours | None = None
    location: OutletLocation | None = None
    stations: list[str] | None = None
    pos_provider: PosProvider | None = None
    is_active: bool | None = None


# --- Menu Item & Newsvendor Economics Schemas ---
class OutletItemOverride(SisaCamelModel):
    """Per-outlet price, cost, batch size, or active override."""

    selling_price_myr: float | None = Field(default=None, ge=0)
    unit_cost_myr: float | None = Field(default=None, ge=0)
    disposal_cost_myr: float | None = Field(default=None, ge=0)
    salvage_value_myr: float | None = Field(default=None, ge=0)
    margin_cu_myr: float | None = None
    waste_cost_co_myr: float | None = None
    critical_ratio: float | None = None
    batch_size: int | None = Field(default=None, ge=1)
    is_active: bool | None = None


class MenuItem(SisaCamelModel):
    """Menu item with Newsvendor economics matching web/src/types/domain.ts."""

    item_id: str
    chain_id: str
    sku_code: str
    name: str
    category: str
    station: str
    unit: MenuItemUnit
    unit_weight_kg: float
    batch_size: int
    shelf_life_hours: int
    unit_cost_myr: float
    selling_price_myr: float
    disposal_cost_myr: float
    salvage_value_myr: float
    margin_cu_myr: float
    waste_cost_co_myr: float
    critical_ratio: float
    pos_aliases: list[str] = Field(default_factory=list)
    outlet_overrides: dict[str, OutletItemOverride] = Field(default_factory=dict)
    is_active: bool = True
    updated_at: str


class MenuItemCreateRequest(SisaCamelModel):
    """Payload for POST /v1/items."""

    item_id: str | None = None
    sku_code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(default="Pastry", min_length=1, max_length=64)
    station: str = Field(default="Pastry", min_length=1, max_length=64)
    unit: MenuItemUnit = "pcs"
    unit_weight_kg: float = Field(default=0.1, gt=0)
    batch_size: int = Field(default=1, ge=1)
    shelf_life_hours: int = Field(default=4, ge=1, le=72)
    unit_cost_myr: float = Field(ge=0)
    selling_price_myr: float = Field(ge=0)
    disposal_cost_myr: float = Field(default=0.0, ge=0)
    salvage_value_myr: float = Field(default=0.0, ge=0)
    pos_aliases: list[str] = Field(default_factory=list)
    outlet_overrides: dict[str, OutletItemOverride] = Field(default_factory=dict)
    is_active: bool = True


class MenuItemPatchRequest(SisaCamelModel):
    """Partial update payload for PATCH /v1/items/{itemId}."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    category: str | None = Field(default=None, min_length=1, max_length=64)
    station: str | None = Field(default=None, min_length=1, max_length=64)
    unit: MenuItemUnit | None = None
    unit_weight_kg: float | None = Field(default=None, gt=0)
    batch_size: int | None = Field(default=None, ge=1)
    shelf_life_hours: int | None = Field(default=None, ge=1, le=72)
    unit_cost_myr: float | None = Field(default=None, ge=0)
    selling_price_myr: float | None = Field(default=None, ge=0)
    disposal_cost_myr: float | None = Field(default=None, ge=0)
    salvage_value_myr: float | None = Field(default=None, ge=0)
    pos_aliases: list[str] | None = None
    outlet_overrides: dict[str, OutletItemOverride] | None = None
    is_active: bool | None = None
