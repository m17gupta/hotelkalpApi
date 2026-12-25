from typing import Literal
from pydantic import Field
from app.schemas.theme_creator import StrictModel

class WebsiteLink(StrictModel):
    label: str = Field(max_length=80)
    href: str = Field(max_length=2000)

class WebsiteItem(StrictModel):
    id: str = Field(pattern=r'^[a-z0-9-]{1,70}$')
    title: str = Field(max_length=160)
    body: str = Field(max_length=2000)
    image: str = Field(default='', max_length=1000)
    mediaId: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9_-]{1,120}$')
    price: str = Field(default='', max_length=60)
    link: WebsiteLink
    category: Literal['transport','hospital','education','shopping','attraction','park','venue','residential_area','other'] | None = None
    distance: str | None = Field(default=None, max_length=80)

class WebsiteReferences(StrictModel):
    formId: str | None = Field(default=None, min_length=1, max_length=120, pattern=r'^[a-zA-Z0-9_-]+$')


class WebsiteSection(StrictModel):
    id: str = Field(pattern=r'^[a-z0-9-]{1,70}$')
    type: Literal['hero','offerings','features','story','gallery','faq','contact','cta','commerce','nearby']
    presentation: Literal['cards', 'rows', 'compact'] | None = None
    mediaId: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9_-]{1,120}$')
    enabled: bool = True
    eyebrow: str = Field(default='', max_length=100)
    title: str = Field(max_length=180)
    body: str = Field(default='', max_length=4000)
    image: str = Field(default='', max_length=1000)
    link: WebsiteLink
    items: list[WebsiteItem] = Field(default_factory=list, max_length=24)
    references: WebsiteReferences | None = None

class WebsitePage(StrictModel):
    id: str = Field(pattern=r'^[a-z0-9-]{1,70}$')
    slug: str = Field(pattern=r'^/$|^/[a-z0-9-]{1,60}$')
    title: str = Field(min_length=1,max_length=120)
    seoDescription: str = Field(max_length=300)
    sections: list[WebsiteSection] = Field(min_length=1,max_length=30)

class WebsiteBrand(StrictModel):
    name: str = Field(min_length=1,max_length=80)
    tagline: str = Field(max_length=180)
    email: str = Field(max_length=180)
    phone: str = Field(max_length=50)
    address: str = Field(max_length=300)

class WebsiteFooter(StrictModel):
    title: str = Field(max_length=180)
    text: str = Field(max_length=500)

class VerticalWebsiteDocument(StrictModel):
    schemaVersion: Literal[1] = 1
    starterKey: Literal['commerce','hotel','travel','professional-services','real-estate','rental','portfolio']
    themeRevisionId: str = Field(min_length=3,max_length=120)
    contentReviewed: bool = False
    brand: WebsiteBrand
    navigation: list[WebsiteLink] = Field(min_length=1,max_length=8)
    footer: WebsiteFooter
    pages: list[WebsitePage] = Field(min_length=1,max_length=12)
    features: dict[str,bool] = Field(max_length=12)

class VerticalWebsiteWrite(StrictModel):
    siteId: str = Field(pattern=r'^[a-z][a-z0-9-]{2,63}$')
    expectedRevisionId: str | None = Field(default=None,max_length=120)
    document: VerticalWebsiteDocument
