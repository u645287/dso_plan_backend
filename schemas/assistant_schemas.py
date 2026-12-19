from typing import Literal, Optional

from pydantic import Field

from schemas.base import StrictModel


class ConversationCreateBody(StrictModel):
    title: Optional[str] = Field(None, max_length=64)


class ConversationUpdateBody(StrictModel):
    title: Optional[str] = Field(None, min_length=1, max_length=64)
    archived: Optional[bool] = None


class PageContext(StrictModel):
    path: Optional[str] = Field(None, max_length=200)
    year: Optional[int] = Field(None, ge=2000, le=2100)
    branch: Optional[str] = Field(None, max_length=64)
    unit_id: Optional[str] = Field(None, pattern=r"^[0-9a-fA-F-]{36}$")


class MessageBody(StrictModel):
    content: str = Field(min_length=1, max_length=2000)
    page_context: Optional[PageContext] = None


class ProposalResultBody(StrictModel):
    status: Literal["applied", "failed", "cancelled"]
    message: Optional[str] = Field(None, max_length=500)


class FeedbackBody(StrictModel):
    score: Literal[1, -1]
    note: Optional[str] = Field(None, max_length=500)
