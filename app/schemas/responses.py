from pydantic import BaseModel
from typing import Any
import uuid


class SessionResponse(BaseModel):
    id: str
    email: str
    tenant_id: str | None = None
    role: str
    name: str | None = None
    isTenantOwner: bool | None = None
    first_name:str | None = None
    last_name:str | None = None
    addresses: list[Any] | None = None
    wishlist: list[Any] | None = None
    agency_id:str | None = None
    permissions: list[str] | None = None
    accessSurface: str | None = None
    mustChangePassword: bool = False


class LoginResponse(BaseModel):
    access_token: str
    expires_at: str
    session: SessionResponse
    workspaces: list[dict[str, Any]] | None = None

class RegisterResponse(BaseModel):
    access_token: str
    expires_at: str
    session: SessionResponse


class BusinessDnaTypographyResponse(BaseModel):
    headingFont: str
    bodyFont: str
    availableFonts: list[str]


class BusinessDnaAnalysisResponse(BaseModel):
    sourceUrl: str
    finalUrl: str
    businessName: str
    websiteUrl: str
    tagline: str
    summary: str
    logoUrl: str
    logoAlt: str
    brandImages: list[str]
    colors: list[str]
    values: list[str]
    typography: BusinessDnaTypographyResponse
    notes: list[str]
    extractedAt: str
    source: str


class PhotoshootReferenceAssetResponse(BaseModel):
    id: str
    imageUrl: str
    label: str
    source: str


class PhotoshootBootstrapResponse(BaseModel):
    businessName: str
    websiteUrl: str
    tagline: str
    summary: str
    colors: list[str]
    values: list[str]
    seedImages: list[PhotoshootReferenceAssetResponse]
    promptSuggestions: list[str]
    suggestedPrompt: str
    notes: list[str]
    extractedAt: str
    source: str


class PhotoshootGeneratedImageResponse(BaseModel):
    id: str
    imageUrl: str
    mimeType: str
    prompt: str
    revisedPrompt: str
    model: str
    size: str
    quality: str
    createdAt: str
    source: str
    shotMode: str | None = None
    viewAngle: str | None = None
    variantLabel: str | None = None


class PhotoshootGenerateResponse(BaseModel):
    prompt: str
    revisedPrompt: str
    generatedImages: list[PhotoshootGeneratedImageResponse]
    notes: list[str]
