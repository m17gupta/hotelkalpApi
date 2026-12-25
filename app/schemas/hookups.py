from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

VERSION = 'business.hookups.v1'
Source = Literal['direct', 'qr', 'nfc', 'share', 'search', 'social', 'referral']
ActionKind = Literal['booking', 'call', 'whatsapp', 'website', 'map', 'review', 'instagram', 'facebook', 'youtube', 'upi', 'catalog', 'action']


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


def safe_url(value: str, schemes=('https',)):
    parsed = urlsplit(value)
    if parsed.scheme not in schemes or parsed.username or parsed.password or any(ord(c) < 32 for c in value):
        raise ValueError('Use a valid public HTTPS link without credentials.')
    if parsed.scheme == 'https' and (not parsed.hostname or parsed.hostname in {'localhost', '127.0.0.1', '::1'}):
        raise ValueError('Use a public HTTPS link.')
    return value


class Action(Strict):
    id: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,39}$')
    kind: ActionKind
    label: str = Field(min_length=1, max_length=60)
    url: str = Field(min_length=1, max_length=1500)

    @model_validator(mode='after')
    def validate_link(self):
        safe_url(self.url, ('tel',) if self.kind == 'call' else ('upi',) if self.kind == 'upi' else ('https',))
        if self.kind == 'call':
            import re
            if not re.fullmatch(r'tel:\+?[0-9 ()-]{5,30}', self.url):
                raise ValueError('Enter a valid phone number.')
        return self


class CatalogItem(Strict):
    id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,80}$')
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default='', max_length=300)
    mediaId: str | None = Field(default=None, max_length=80)
    url: str = Field(min_length=1, max_length=1500)
    _url = field_validator('url')(safe_url)


class Presentation(Strict):
    order: list[Literal['links','gallery','catalog']] = Field(min_length=3, max_length=3)
    catalog: Literal['grid','list'] = 'grid'

    @field_validator('order')
    @classmethod
    def unique_sections(cls, value):
        if len(set(value)) != 3:
            raise ValueError('Use each section once.')
        return value


class BusinessDetails(Strict):
    businessType: str | None = None
    checkIn: str | None = None
    checkOut: str | None = None
    stars: int | None = Field(None, ge=1, le=5)
    opens: str | None = None
    closes: str | None = None
    links: list[Action] = Field(default_factory=list, max_length=20)


class Content(Strict):
    presentation: Presentation | None = None
    profileSource: Literal['snapshot', 'business'] = 'snapshot'
    countryCode: str | None = Field(default=None, pattern=r'^[a-z]{2}$')
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default='', max_length=1200)
    address: str = Field(default='', max_length=300)
    logoMediaId: str | None = Field(default=None, max_length=80)
    paymentQrMediaId: str | None = Field(default=None, max_length=80)
    galleryName: str = Field(default='Gallery', min_length=1, max_length=80)
    galleryMediaIds: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(default_factory=list, max_length=12)
    actions: list[Action] = Field(default_factory=list, max_length=20)
    catalog: list[CatalogItem] = Field(default_factory=list, max_length=24)

    @field_validator('galleryName')
    @classmethod
    def gallery_name(cls, value):
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError('Use a gallery name without control characters.')
        return value

    @model_validator(mode='after')
    def unique_ids(self):
        for ids in ([a.id for a in self.actions], [a.id for a in self.catalog], self.galleryMediaIds):
            if len(ids) != len(set(ids)): raise ValueError('Duplicate item identifiers are not allowed.')
        if set(a.id for a in self.actions) & set(a.id for a in self.catalog):
            raise ValueError('Actions and catalog items must have distinct identifiers.')
        if any(a.id == 'payment-qr' for a in self.actions):
            raise ValueError('The payment-qr identifier belongs to the payment QR image.')
        return self


class Command(Strict):
    expectedVersion: int = Field(ge=0)


class Draft(Command):
    slug: str = Field(min_length=2, max_length=80, pattern=r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
    content: Content


class Visit(Strict):
    device: Literal['mobile', 'tablet', 'desktop', 'unknown'] = 'unknown'
    eventId: UUID
    source: Source = 'direct'


class Event(Strict):
    eventId: UUID
    receipt: str = Field(min_length=40, max_length=1500)
    kind: Literal['booking_click', 'call_click', 'gallery_click', 'catalog_click', 'action_click']
    target: str = Field(max_length=80)


class Image(Strict):
    id: str
    url: str
    alt: str


class PublicCatalog(CatalogItem):
    image: Image | None


class PublicContent(Content):
    logo: Image | None
    paymentQr: Image | None
    gallery: list[Image]
    catalog: list[PublicCatalog]


class Decisions(Strict):
    edit: bool
    publish: bool
    editBusiness: bool = False


class SavedDraft(Strict):
    revisionId: str | None
    slug: str
    content: Content


class WorkspaceResponse(Strict):
    details: BusinessDetails = Field(default_factory=BusinessDetails)
    presentationSupported: bool = True
    contractVersion: Literal['business.hookups.v1'] = VERSION
    businessId: str
    hookupId: str | None
    version: int
    status: Literal['draft','preview','published','unpublished']
    permissions: Decisions
    vertical: str
    publicUrl: str | None
    proposedUrl: str | None = None
    qrUrl: str | None
    nfcUrl: str | None
    publishedRevisionId: str | None
    previewed: bool
    hasUnpublishedChanges: bool
    draft: SavedDraft
    observedAt: str
    replayed: bool = False


class PublicResponse(Strict):
    details: BusinessDetails = Field(default_factory=BusinessDetails)
    contractVersion: Literal['business.hookups.v1'] = VERSION
    hookupId: str
    revisionId: str
    path: str
    canonicalUrl: str
    preview: bool
    content: PublicContent
    redirect: bool = False


class SavedGallery(Strict):
    id: str
    name: str = Field(min_length=1, max_length=80)
    revisionId: str
    mediaIds: list[str] = Field(max_length=12)
    source: Literal['draft'] = 'draft'


class GalleryMaterial(Image):
    filename: str
    foldername: str
    tags: list[str]
    type: Literal['image'] = 'image'


class GalleryMediaResponse(Strict):
    contractVersion: Literal['business.hookups.v1'] = VERSION
    businessId: str
    success: Literal[True] = True
    gallery: SavedGallery
    data: list[GalleryMaterial] = Field(max_length=12)


class LinkResponse(Strict):
    contractVersion: Literal['business.hookups.v1'] = VERSION
    hookupId: str | None = None
    path: str
    canonicalUrl: str


class ReceiptResponse(Strict):
    contractVersion: Literal['business.hookups.v1'] = VERSION
    accepted: bool
    duplicate: bool
    receipt: str | None = None


class DailyCount(Strict):
    date: str
    kind: str
    count: int


class TargetCount(Strict):
    kind: str
    target: str
    count: int


class AnalyticsResponse(Strict):
    contractVersion: Literal['business.hookups.v1'] = VERSION
    businessId: str
    hookupId: str | None
    from_date: str = Field(alias='from')
    to: str
    timezone: Literal['UTC']
    source: Source | None
    counts: dict[str, int]
    sources: dict[str, int]
    daily: list[DailyCount]
    targets: list[TargetCount]
    devices: dict[str, int]
    pages: dict[str, int]
    observedAt: str
    retentionDays: int
    metric: str
