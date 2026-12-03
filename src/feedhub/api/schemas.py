"""Request and response bodies."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from feedhub.models import FeedStatus

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
TagName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- auth / users -------------------------------------------------------------------------


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=256)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int


class UserOut(ORMModel):
    id: int
    email: str
    is_admin: bool
    created_at: datetime


class PasswordChange(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=256)


# --- folders / tags -----------------------------------------------------------------------


class FolderIn(BaseModel):
    name: Name


class FolderOut(ORMModel):
    id: int
    name: str


class TagIn(BaseModel):
    name: TagName


class TagOut(BaseModel):
    id: int
    name: str
    subscription_count: int


# --- feeds / subscriptions ----------------------------------------------------------------


class FeedOut(ORMModel):
    id: int
    url: str
    site_url: str | None
    title: str | None
    status: FeedStatus
    last_fetched_at: datetime | None
    last_success_at: datetime | None
    next_fetch_at: datetime
    error_count: int
    last_error: str | None


class SubscriptionCreate(BaseModel):
    url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)]
    title: Annotated[str, StringConstraints(max_length=1024)] | None = None
    folder_id: int | None = None
    tags: list[TagName] = Field(default_factory=list, max_length=50)
    # Look for <link rel=alternate> when the URL is a web page instead of a feed.
    discover: bool = True


class SubscriptionUpdate(BaseModel):
    title: Annotated[str, StringConstraints(max_length=1024)] | None = None
    folder_id: int | None = None
    tags: list[TagName] | None = Field(default=None, max_length=50)


class SubscriptionOut(BaseModel):
    id: int
    title: str
    custom_title: str | None
    folder: FolderOut | None
    tags: list[str]
    unread_count: int
    feed: FeedOut
    created_at: datetime


# --- entries ------------------------------------------------------------------------------


class EntryOut(BaseModel):
    id: int
    feed_id: int
    subscription_id: int | None
    feed_title: str | None
    url: str | None
    title: str | None
    author: str | None
    summary: str | None
    content_html: str | None
    published_at: datetime
    updated_at: datetime | None
    read: bool
    starred: bool


class EntryPageOut(BaseModel):
    items: list[EntryOut]
    next_cursor: str | None


class EntryStateUpdate(BaseModel):
    read: bool | None = None
    starred: bool | None = None


class MarkReadRequest(BaseModel):
    entry_ids: list[int] | None = Field(default=None, max_length=1000)
    subscription_id: int | None = None
    folder_id: int | None = None
    before: datetime | None = None
    # Guard against an empty body silently marking the whole library read.
    all: bool = False


class MarkReadResponse(BaseModel):
    marked: int


class CountsOut(BaseModel):
    unread: int
    starred: int


class SearchHitOut(BaseModel):
    entry: EntryOut
    rank: float
    headline: str | None


class SearchResponse(BaseModel):
    total: int
    items: list[SearchHitOut]


# --- OPML / admin -------------------------------------------------------------------------


class ImportResponse(BaseModel):
    added: int
    already_subscribed: int
    invalid: list[str]


class RefreshResponse(BaseModel):
    queued: bool


class HealthOut(BaseModel):
    status: str
    database: bool
    redis: bool
