from typing import Any, TypeAlias
from pydantic import BaseModel, ConfigDict, Field


LocalizedText: TypeAlias = dict[str, str]


class PageBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str | None = None
    type: str = "section"
    version: str = "1.0"
    enabled: bool = True
    variant: str = "default"
    content: list[Any] | dict[str, Any] = Field(default_factory=list)
    adminTitle: str | dict[str, Any] | None = None
    layout: str | None = None
    props: dict[str, Any] = Field(default_factory=dict)
    columns: list[Any] | int | None = None
    dataSource: dict[str, Any] = Field(default_factory=dict)
    visibility: dict[str, Any] = Field(default_factory=dict)
    style: dict[str, Any] = Field(default_factory=dict)
    analytics: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, Any] = Field(default_factory=dict)


class PageCreate(BaseModel):
    title: LocalizedText
    slug: str
    content: list[PageBlock] = Field(default_factory=list)
    isPublished: bool = False
    metaTitle: LocalizedText | None = None
    metaDescription: LocalizedText | None = None
    status: str | None = None
    type: str | None = None
    template: str | None = None
    isHomepage: bool | None = False
    isHomePage: bool | None = False
    isHome: bool | None = False
    schemaVersion: str = "2.0.0"
    templateFamily: str | None = None
    templateVersion: str | None = None
    seedRevision: str | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    fallbackPolicy: str = "database_first"


class PageUpdate(BaseModel):
    title: LocalizedText | None = None
    slug: str | None = None
    content: list[PageBlock] | None = None
    isPublished: bool | None = None
    metaTitle: LocalizedText | None = None
    metaDescription: LocalizedText | None = None
    status: str | None = None
    type: str | None = None
    template: str | None = None
    isHomepage: bool | None = None
    isHomePage: bool | None = None
    isHome: bool | None = None
    schemaVersion: str | None = None
    templateFamily: str | None = None
    templateVersion: str | None = None
    seedRevision: str | None = None
    provenance: dict[str, Any] | None = None
    fallbackPolicy: str | None = None


class HeaderThemeConfig(BaseModel):
    layout: str | None = None
    stickyHeader: bool | None = None
    transparentHeader: bool | None = None
    darkMode: bool | None = None
    container: str | None = None
    headerHeight: int | None = None
    isActive: bool | None = None


class HeaderLogoConfig(BaseModel):
    text: str | LocalizedText | None = None
    image: str | None = None
    mobileImage: str | None = None
    alt: str | None = None
    link: str | None = None
    isActive: bool | None = None


class HeaderWebsiteNameConfig(BaseModel):
    title: str | LocalizedText | None = None
    subTitle: str | LocalizedText | None = None
    url: str | None = None
    isActive: bool | None = None


class HeaderAnnouncementConfig(BaseModel):
    enabled: bool | None = None
    text: str | LocalizedText | None = None
    bgColor: str | None = None
    textColor: str | None = None
    closable: bool | None = None
    isActive: bool | None = None


class HeaderTopbarItem(BaseModel):
    type: str | None = None
    label: str | LocalizedText | None = None
    isActive: bool | None = None
    path: str | None = None


class HeaderTopbarConfig(BaseModel):
    enabled: bool | None = None
    leftItems: list[HeaderTopbarItem] | None = None
    rightItems: list[HeaderTopbarItem] | None = None
    isActive: bool | None = None


class HeaderMenuItem(BaseModel):
    label: str | LocalizedText | None = None
    path: str | None = None
    icon: str | None = None
    badge: str | None = None
    target: str | None = None
    description: str | LocalizedText | None = None
    megaMenu: bool | None = None
    menuKey: str | None = None
    permalinkType: str | None = None
    permalinkTarget: str | None = None
    children: list["HeaderMenuItem"] | None = None
    isActive: bool | None = None
    model_config = ConfigDict(extra="allow")


class HeaderActionItem(BaseModel):
    type: str
    icon: str | None = None
    path: str | None = None
    popup: bool | None = None
    count: int | None = None
    subtotal: float | None = None
    label: str | LocalizedText | None = None
    isActive: bool | None = None


class HeaderAuthButton(BaseModel):
    label: str | None = None
    path: str | None = None
    isActive: bool | None = None


class HeaderLoggedInActions(BaseModel):
    profile: str | None = None
    logout: str | None = None


class HeaderAuthConfig(BaseModel):
    enabled: bool | None = None
    login: HeaderAuthButton | None = None
    register_button: HeaderAuthButton | None = Field(default=None, alias="register")
    showWhenLoggedIn: HeaderLoggedInActions | None = None


class HeaderSelectOption(BaseModel):
    label: str | None = None
    value: str | None = None


class HeaderSelectConfig(BaseModel):
    enabled: bool | None = None
    default: str | None = None
    options: list[HeaderSelectOption] | None = None


class HeaderMobileMenuConfig(BaseModel):
    enabled: bool | None = None
    position: str | None = None
    showSearch: bool | None = None
    showAuth: bool | None = None


class HeaderSeoConfig(BaseModel):
    title: str | None = None
    description: str | None = None
    keywords: list[str] | None = None


class MenuLink(BaseModel):
    title: str
    href: str
    target: str | None = None
    description: str | None = None
    icon: str | None = None
    badge: str | None = None
    resourceRef: dict[str, Any] | None = None


class MenuSection(BaseModel):
    heading: str
    links: list[MenuLink]


class MenuColumn(BaseModel):
    sections: list[MenuSection]
    width: str | None = None


class MenuPromo(BaseModel):
    img: str | None = None
    href: str | None = None
    alt: str | None = None
    title: str | None = None
    description: str | None = None
    ctaLabel: str | None = None


class MenuPresentation(BaseModel):
    desktopMode: str | None = None
    mobileMode: str | None = None
    interaction: str | None = None
    alignment: str | None = None
    maxWidth: str | int | None = None
    promoPosition: str | None = None


class MenuCreate(BaseModel):
    key: str
    title: str
    columns: list[MenuColumn]
    promo: MenuPromo | None = None
    isActive: bool | None = None
    location: str | None = None
    presentation: MenuPresentation | None = None
    schemaVersion: str | None = "2.0.0"
    templateKey: str | None = None


class MenuUpdate(BaseModel):
    title: str | None = None
    columns: list[MenuColumn] | None = None
    promo: MenuPromo | None = None
    isActive: bool | None = None
    location: str | None = None
    presentation: MenuPresentation | None = None
    schemaVersion: str | None = None
    templateKey: str | None = None


class HeaderCreate(BaseModel):
    name: str | None = None
    status: bool | None = None
    theme: HeaderThemeConfig | None = None
    logo: HeaderLogoConfig | None = None
    WebsiteName: HeaderWebsiteNameConfig | None = None
    announcement: HeaderAnnouncementConfig | None = None
    topbar: HeaderTopbarConfig | None = None
    menu: list[HeaderMenuItem] | None = None
    actions: list[HeaderActionItem] | None = None
    auth: HeaderAuthConfig | None = None
    language: HeaderSelectConfig | None = None
    currency: HeaderSelectConfig | None = None
    mobileMenu: HeaderMobileMenuConfig | None = None
    seo: HeaderSeoConfig | None = None
    menuKey: str | None = None
    schemaVersion: str | None = "2.0.0"
    templateKey: str | None = None
    model_config = ConfigDict(extra="allow")


class HeaderUpdate(HeaderCreate):
    pass


class FooterPropsModel(BaseModel):
    theme: str | None = None
    paddingTop: str | int | None = None
    paddingBottom: str | int | None = None
    watermark: str | None = None
    showBackToTop: bool | None = None


class BrandBlockPropsModel(BaseModel):
    alignment: str | None = None


class SocialLinksBlockPropsModel(BaseModel):
    shape: str | None = None


class LinkGroupBlockPropsModel(BaseModel):
    title: str | None = None
    menuKey: str | None = None


class BottomBarBlockPropsModel(BaseModel):
    copyright: str | None = None


class ImageItemPropsModel(BaseModel):
    src: str | None = None
    alt: str | None = None
    width: int | None = None


class ImageItemModel(BaseModel):
    id: str | None = None
    type: str | None = "image"
    props: ImageItemPropsModel | None = None


class TextItemPropsModel(BaseModel):
    content: str | None = None
    tag: str | None = None


class TextItemModel(BaseModel):
    id: str | None = None
    type: str | None = "text"
    props: TextItemPropsModel | None = None


class LinkItemPropsModel(BaseModel):
    label: str | None = None
    href: str | None = None
    icon: str | None = None


class LinkItemModel(BaseModel):
    id: str | None = None
    type: str | None = "link"
    props: LinkItemPropsModel | None = None


class FooterBlockItemModel(BaseModel):
    id: str | None = None
    type: str | None = None
    props: Any = None


class FooterBlockModel(BaseModel):
    id: str | None = None
    type: str | None = None
    component: str | None = None
    props: Any = None
    items: list[FooterBlockItemModel] | None = None


class FooterCreate(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str | None = None
    type: str | None = None
    component: str | None = None
    variant: str | None = None
    props: FooterPropsModel | None = None
    blocks: list[FooterBlockModel] | None = None
    isActive: bool | None = None
    tenant_slug: str | None = None
    document_key: str | None = None
    schemaVersion: str | None = "2.0.0"
    templateKey: str | None = None
    brand: dict[str, Any] | None = None
    socialLinks: list[Any] | None = None
    quickLinksColumns: list[Any] | None = None
    contact: dict[str, Any] | None = None
    bottomBar: dict[str, Any] | None = None
    patent: Any = None


class FooterUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str | None = None
    type: str | None = None
    component: str | None = None
    variant: str | None = None
    props: FooterPropsModel | None = None
    blocks: list[FooterBlockModel] | None = None
    isActive: bool | None = None
    document_key: str | None = None
    schemaVersion: str | None = None
    templateKey: str | None = None
    brand: dict[str, Any] | None = None
    socialLinks: list[Any] | None = None
    quickLinksColumns: list[Any] | None = None
    contact: dict[str, Any] | None = None
    bottomBar: dict[str, Any] | None = None
    patent: Any = None


class ProposalCreate(BaseModel):
    category: str | None = None
    id: str | None = None
    name: str | None = None
    html: str | None = None
    meta: dict | None = None
    type: str | None = None
    category: str | None = None
    templateId: str | None = None
    eventType: str | None = None
    isActive: bool | None = None
    createdAt: str | int | None = None
    updatedAt: str | None = None
    data: dict | None = None
    props: dict | None = None
    propsSchema: dict | None = None
    pageStyle: dict | None = None
    mainTemplateId: str | None = None
    bodyTemplateId: str | None = None


class BlogCategoryCreate(BaseModel):
    name: str
    slug: str


class BlogCategoryUpdate(BaseModel):
    name: str | None = None
    slug: str | None = None


class TagCreate(BaseModel):
    name: str
    slug: str


class TagUpdate(BaseModel):
    name: str | None = None
    slug: str | None = None


class FaqItem(BaseModel):
    question: str
    answer: str


class SeoMetadata(BaseModel):
    title: str = ""
    description: str = ""
    keyword: str = ""
    canonical: str = ""
    ogImage: str = ""
    twitterImage: str = ""


class BlogBlock(BaseModel):
    id: str
    type: str
    data: dict[str, Any] = Field(default_factory=dict)
    order: int = Field(ge=0)


class BlogCreate(BaseModel):
    model_config = ConfigDict(extra="allow")

    title: str
    slug: str = Field(pattern=r"^[a-z0-9-]+$")
    category: str
    author: str = ""
    tags: list[str] = Field(default_factory=list)
    summary: str = ""
    description: str = ""
    introduction: str = ""
    image: str = ""
    featuredImage: str = ""
    date: str = ""
    blocks: list[BlogBlock] = Field(default_factory=list)
    faq: list[FaqItem] = Field(default_factory=list)
    seo: SeoMetadata = Field(default_factory=SeoMetadata)
    status: str = "draft"
    publishDate: str | None = None


class BlogUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")

    title: str | None = None
    slug: str | None = None
    category: str | None = None
    author: str | None = None
    tags: list[str] | None = None
    summary: str | None = None
    description: str | None = None
    introduction: str | None = None
    image: str | None = None
    featuredImage: str | None = None
    date: str | None = None
    blocks: list[BlogBlock] | None = None
    faq: list[FaqItem] | None = None
    seo: SeoMetadata | None = None
    status: str | None = None
    publishDate: str | None = None

class Fields(BaseModel):
    id: str | None = None
    type: str
    name: str
    label: str
    placeholder: str | None = None
    required: bool = False
    value: str | None = None
    helperText: str | None = None
    options: list[str] | None = None

class ContentTypeFeatures(BaseModel):
    draftAndPublish: bool | None = None
    enableSEO: bool | None = None
    publicApiAccess: bool | None = None
    enableSoftDelete: bool | None = None

class ContentTypeCreate(BaseModel):
    id: str | None = None
    name: str
    slug: str
    singularName: str | None = None
    pluralName: str | None = None
    description: str | None = None
    icon: str | None = None
    color: str | None = None
    createdAt: str | None = None
    updatedAt: str | None = None
    fields: list[Fields] | None = None
    settings: dict[str, Any] | None = None
    features: ContentTypeFeatures | None = None

class ContentTypeUpdate(BaseModel):
    id: str | None = None
    name: str | None = None
    slug: str | None = None
    singularName: str | None = None
    pluralName: str | None = None
    description: str | None = None
    icon: str | None = None
    color: str | None = None
    createdAt: str | None = None
    updatedAt: str | None = None
    fields: list[Fields] | None = None
    settings: dict[str, Any] | None = None
    features: ContentTypeFeatures | None = None

class ContentEntryCreate(BaseModel):
    data: dict[str, Any]
    status: str = "published"

class ContentEntryUpdate(BaseModel):
    data: dict[str, Any] | None = None
    status: str | None = None
