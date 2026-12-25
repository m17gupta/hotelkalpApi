from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, field_validator, model_validator

Capability = Literal["text", "image", "video"]
BillingSource = Literal["provider", "kalptree"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ConnectionCreate(StrictModel):
    displayName: str = Field(min_length=2, max_length=120)
    provider: Literal["google", "openai", "anthropic"] = "google"
    projectLabel: str = Field(default="", max_length=120)
    ownership: Literal["personal", "business"] = "personal"
    authorizedUserIds: list[str] = Field(default_factory=list, max_length=100)
    apiKey: SecretStr

    @field_validator("apiKey")
    @classmethod
    def key_length(cls, value):
        key = value.get_secret_value()
        if not 16 <= len(key) <= 4096 or any(c.isspace() for c in key):
            raise ValueError("Enter a valid provider API key.")
        return value

    @model_validator(mode="after")
    def personal_is_private(self):
        if self.ownership == "personal" and self.authorizedUserIds:
            raise ValueError("Personal connections cannot be shared.")
        return self


class ConnectionEdit(StrictModel):
    expectedVersion: int = Field(ge=1)
    displayName: str = Field(min_length=2, max_length=120)
    projectLabel: str = Field(default="", max_length=120)
    authorizedUserIds: list[str] = Field(default_factory=list, max_length=100)
    apiKey: SecretStr | None = None

    @field_validator("apiKey")
    @classmethod
    def key_length(cls, value):
        return ConnectionCreate.key_length(value) if value is not None else value


class VersionRequest(StrictModel):
    expectedVersion: int = Field(ge=1)


class AISettingsWrite(StrictModel):
    expectedVersion: int = Field(ge=1)
    enabled: StrictBool
    imageGenerationEnabled: StrictBool
    textGenerationEnabled: StrictBool
    ownConnectionsEnabled: StrictBool


class AIUsageControls(StrictModel):
    enabled: bool
    imageGenerationEnabled: bool
    textGenerationEnabled: bool
    ownConnectionsEnabled: bool


class AIEffectivePolicy(StrictModel):
    enabled: bool
    byokEnabled: bool
    connectionSetupAllowed: bool
    managedEnabled: bool
    capabilities: list[Capability]
    runtimeAvailable: bool
    source: str
    agent: dict[str, Any]


class AICreditPurchase(StrictModel):
    available: Literal[False]
    reason: str
    billingPath: Literal["/platform/commercial/current"]
    walletAuthority: Literal["commercial"]


class AISettingsView(StrictModel):
    contractVersion: Literal[1]
    businessId: str
    syncedAt: datetime
    version: int | None
    source: Literal["business_blueprints_v2.platform.features"]
    configured: AIUsageControls
    canManage: bool
    activationAuthority: Literal["platform_admin"]
    effective: AIEffectivePolicy
    grantedCapabilities: list[str]
    purchase: AICreditPurchase


class AIDraftingPreferences(StrictModel):
    language: str = Field(default="", max_length=35, pattern=r"^$|^[a-zA-Z]{2,8}(-[a-zA-Z0-9]{1,8})*$")
    tone: Literal["neutral", "professional", "friendly"] = "professional"
    brandGuidance: str = Field(default="", max_length=2000)
    contextSource: Literal["selected_record"] = "selected_record"
    maxInputChars: int = Field(default=4000, ge=256, le=16000)


class AIPreferencesWrite(StrictModel):
    expectedVersion: int = Field(ge=1)
    preferences: AIDraftingPreferences


class AIPreferencesView(StrictModel):
    contractVersion: Literal[1] = 1
    businessId: str
    version: int | None
    canManage: bool
    preferences: AIDraftingPreferences
    maxInputCharsCeiling: int
    source: Literal["business_blueprints_v2.aiContext.draftingPreferences"] = "business_blueprints_v2.aiContext.draftingPreferences"


class AIMetrics(StrictModel):
    jobs: int = Field(ge=0)
    requests: int = Field(ge=0)
    inputTokens: int = Field(ge=0)
    outputTokens: int = Field(ge=0)
    images: int = Field(ge=0)
    creditsUsed: int = Field(ge=0)


class AIUsageGroup(AIMetrics):
    provider: str
    model: str
    billingSource: BillingSource
    capability: Capability
    purpose: str
    status: str


class AIAnalyticsView(StrictModel):
    contractVersion: Literal[1]
    businessId: str
    scope: Literal["business", "personal"]
    from_: datetime = Field(alias="from")
    to: datetime
    syncedAt: datetime
    totals: AIMetrics
    groups: list[AIUsageGroup]
    groupsTruncated: bool
    providerAccountCost: None
    costStatus: Literal["unavailable"]
    note: str


class DefaultWrite(StrictModel):
    expectedVersion: int = Field(ge=0)
    scope: Literal["personal", "business"] = "personal"
    connectionId: str = Field(min_length=1, max_length=48)
    model: str = Field(min_length=1, max_length=120)
    billingSource: BillingSource
    quality: Literal["standard"] = "standard"


class JobCreate(StrictModel):
    purpose: str = Field(min_length=3, max_length=120, pattern=r"^[a-z][a-z0-9_.-]+$")
    capability: Capability
    prompt: str = Field(min_length=1, max_length=16000)
    # Explicit even when selecting a default: no automatic billing source switch.
    billingSource: BillingSource
    connectionId: str | None = Field(default=None, max_length=48)
    model: str | None = Field(default=None, max_length=120)
    quality: Literal["standard"] = "standard"
    maxCredits: int = Field(default=0, ge=0, le=1000000)
