from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class AssetSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    logoId: str | None = Field(default=None, max_length=100)
    logoOnLightId: str | None = Field(default=None, max_length=100)
    logoOnDarkId: str | None = Field(default=None, max_length=100)
    faviconId: str | None = Field(default=None, max_length=100)


class AssetMetadata(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    label: str = Field(default='', max_length=120)
    kind: Literal['logo', 'favicon', 'other'] = 'logo'
    background: Literal['any', 'light', 'dark'] = 'any'
    category: str = Field(default='', max_length=60)


class AssetMetadataEdit(AssetMetadata):
    revision: int = Field(ge=1)


class AssetSelectionEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: int = Field(ge=1)
    selection: AssetSelection


class AssetItem(AssetMetadata):
    id: str
    url: str
    revision: int
    width: int
    height: int
    hasTransparency: bool
    mimeType: str
    bytes: int
    invoiceReady: bool


class AssetPolicy(BaseModel):
    mimeTypes: list[str]
    maxBytes: int
    maxWidth: int
    maxHeight: int
    invoiceBackground: Literal['light']
    missingLogo: Literal['business-name-text']


class AssetResult(BaseModel):
    contractVersion: Literal['business.brand-assets.v1']
    item: AssetItem


class AssetLibrary(BaseModel):
    contractVersion: Literal['business.brand-assets.v1']
    version: int | None
    selection: AssetSelection
    items: list[AssetItem]
    total: int
    nextOffset: int | None
    policy: AssetPolicy


class AssetError(BaseModel):
    contractVersion: Literal['business.brand-assets.errors.v1']
    detail: str | dict
    code: str
    message: str | dict
    correlationId: str
    retryable: bool
    outcomeUncertain: bool
    guidance: str
