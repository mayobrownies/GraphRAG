"""Read and update the authenticated user's profile."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, StringConstraints

from app.core.auth import current_user
from app.core.deps import get_document_db
from app.core.errors import UsernameTaken
from app.repositories.document_db import DocumentDB
from app.schemas.auth import User

router = APIRouter(tags=["account"])


class ProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    email: str | None
    username: str | None


class UsernameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=30)]


@router.get("/me")
async def get_me(
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
) -> ProfileResponse:
    return ProfileResponse.model_validate(await db.ensure_profile(user.id, user.email))


@router.put("/me/username")
async def update_username(
    body: UsernameRequest,
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
) -> ProfileResponse:
    await db.ensure_profile(user.id, user.email)
    try:
        profile = await db.set_username(user.id, body.username)
    except UsernameTaken as error:
        raise HTTPException(status.HTTP_409_CONFLICT, "That username is already taken") from error
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Profile not found")
    return ProfileResponse.model_validate(profile)
