from datetime import datetime, UTC
from typing import Optional
from pydantic import BaseModel, Field, ConfigDict

from app.models.base import TimestampDocument


class BizCredContact(BaseModel):
    name: str
    role: str
    email: str
    phone: str


class BizCredRecord(BaseModel):
    id: str
    group: str
    label: str
    key: str
    value: str
    url: str = ""
    loginType: str = ""
    secret: bool = False
    linkedProjects: list[str] = []
    notes: str = ""
    provider: Optional[str] = None
    details: Optional[dict[str, str]] = None


class BizCredSettings(BaseModel):
    autofill: bool = True
    revealValues: bool = False
    activityLog: bool = True
    watchMode: bool = False
    visibleGroups: list[str] = []


class BizCredActivityEvent(BaseModel):
    message: str
    at: str


class BizCredBusiness(TimestampDocument):
    name: str
    website: str = ""
    industry: str = ""
    status: str = "Draft"
    owner: str = ""
    environment: str = ""
    contacts: list[BizCredContact] = []
    records: list[BizCredRecord] = []
    settings: Optional[BizCredSettings] = None
    favorite: bool = False
    notes: list[str] = []
    activityLog: list[BizCredActivityEvent] = []

    class Settings:
        name = "bizcred_businesses"
