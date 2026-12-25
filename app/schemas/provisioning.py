from typing import Any, Literal

from pydantic import BaseModel, Field


class ProvisioningAgencyIntent(BaseModel):
    mode: Literal["existing", "new"]
    agency_id: str | None = Field(default=None, alias="agencyId")
    requested_slug: str | None = Field(default=None, alias="requestedSlug")
    name: str | None = None
    owner_email: str | None = Field(default=None, alias="ownerEmail")
    password: str | None = None
    region: str = "in"


class ProvisioningVerticalAuthorityIntent(BaseModel):
    definition_version: int = Field(alias="definitionVersion", gt=0)
    definition_checksum: str = Field(
        alias="definitionChecksum",
        pattern=r"^sha256:[a-f0-9]{64}$",
    )
    lifecycle_status: Literal["approved"] = Field(default="approved", alias="lifecycleStatus")


class ProvisioningBusinessIntent(BaseModel):
    requested_slug: str = Field(alias="requestedSlug", min_length=3, max_length=120)
    display_name: str = Field(alias="displayName", min_length=2, max_length=255)
    business_type: str | None = Field(default=None, alias="businessType")
    vertical_code: str = Field(alias="verticalCode")
    infra_mode: Literal["shared", "dedicated"] = Field(alias="infraMode")
    dedicated_profile_id: str | None = Field(default=None, alias="dedicatedProfileId")
    vertical_authority: ProvisioningVerticalAuthorityIntent | None = Field(default=None, alias="verticalAuthority")


class ProvisioningOwnerIntent(BaseModel):
    email: str
    name: str | None = None
    password: str | None = None
    account_mode: Literal["invite"] = Field(default="invite", alias="accountMode")


class ProvisioningCapabilityIntent(BaseModel):
    catalogue_version: str = Field(alias="catalogueVersion")
    requested_codes: list[str] = Field(default_factory=list, alias="requestedCodes")


class ProvisioningLocalizationIntent(BaseModel):
    languages: list[str] = Field(default_factory=list)
    primary_language: str | None = Field(default=None, alias="primaryLanguage")
    currencies: list[str] = Field(default_factory=list)
    primary_currency: str | None = Field(default=None, alias="primaryCurrency")


class ProvisioningWebsiteIntent(BaseModel):
    pages: list[str] = Field(default_factory=list)
    sections: list[str] = Field(default_factory=list)
    seed: dict[str, Any] = Field(default_factory=dict)
    requested_domains: list[str] = Field(default_factory=list, alias="requestedDomains")


class ProvisioningIntent(BaseModel):
    schema_version: Literal["1.0.0"] = Field(default="1.0.0", alias="schemaVersion")
    environment_id: str | None = Field(default=None, alias="environmentId", min_length=3, max_length=120)
    draft_id: str | None = Field(default=None, alias="draftId")
    expected_draft_revision: int | None = Field(default=None, alias="expectedDraftRevision")
    agency: ProvisioningAgencyIntent
    business: ProvisioningBusinessIntent
    owner: ProvisioningOwnerIntent
    capabilities: ProvisioningCapabilityIntent
    localization: ProvisioningLocalizationIntent = Field(default_factory=ProvisioningLocalizationIntent)
    business_profile: dict[str, Any] = Field(default_factory=dict, alias="businessProfile")
    brand_intent: dict[str, Any] = Field(default_factory=dict, alias="brandIntent")
    business_blueprint: dict[str, Any] = Field(default_factory=dict, alias="businessBlueprint")
    website_intent: ProvisioningWebsiteIntent = Field(default_factory=ProvisioningWebsiteIntent, alias="websiteIntent")


class InvitationAcceptRequest(BaseModel):
    token: str = Field(min_length=32)
