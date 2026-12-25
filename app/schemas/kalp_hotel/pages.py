from pydantic import BaseModel


class CreatePageRequest(BaseModel):
    title: str = ""
    slug: str = ""
    subtitle: str | None = None
    sections: list | None = None
    content: list | None = None
    meta_title: str | None = None
    meta_description: str | None = None
    image: str | None = None
    is_published: bool = False


class UpdatePageBySlugRequest(BaseModel):
    slug: str
    title: str | None = None
    subtitle: str | None = None
    sections: list | None = None
    content: list | None = None
    meta_title: str | None = None
    meta_description: str | None = None
    image: str | None = None
    is_published: bool | None = None


class UpdatePageByIdRequest(BaseModel):
    title: str | None = None
    slug: str | None = None
    subtitle: str | None = None
    sections: list | None = None
    content: list | None = None
    meta_title: str | None = None
    meta_description: str | None = None
    image: str | None = None
    is_published: bool | None = None


class PageResponse(BaseModel):
    id: str
    title: str
    slug: str
    subtitle: str | None
    sections: list | None
    content: list | None
    meta_title: str | None
    meta_description: str | None
    image: str | None
    is_published: bool
    created_at: str
    updated_at: str
