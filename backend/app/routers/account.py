"""
Account: the signed-in user's profile
get the current profile (id, email, username); the first call after sign-in creates the profile row
set a custom username (3 to 30 characters, unique across users)
The header shows the username when there is one, else the Google name
"""

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.auth import current_user
from app.core.deps import get_document_db
from app.core.errors import UsernameTaken
from app.repositories.document_db import DocumentDB
from app.schemas.auth import User
from app.schemas.profile import MAX_USERNAME_LENGTH, MIN_USERNAME_LENGTH, ProfileRecord, UsernameInput

router = APIRouter(prefix="/me", tags=["account"])

BAD_NAME = {422: {"description": "Not 3 to 30 characters"}}
NAME_TAKEN = {status.HTTP_409_CONFLICT: {"description": "Another user already has this username"}}


@router.get("")
async def get_me(user: User = Depends(current_user), db: DocumentDB = Depends(get_document_db)) -> ProfileRecord:
    # ensure_profile creates the row on first sign-in and just reads it afterwards
    return ProfileRecord.model_validate(await db.ensure_profile(user.id, user.email))


@router.put("/username", responses={**BAD_NAME, **NAME_TAKEN})
async def set_username(
    body: UsernameInput,
    user: User = Depends(current_user),
    db: DocumentDB = Depends(get_document_db),
) -> ProfileRecord:
    username = body.username.strip()
    if not MIN_USERNAME_LENGTH <= len(username) <= MAX_USERNAME_LENGTH:
        raise HTTPException(
            422,
            f"Username must be {MIN_USERNAME_LENGTH} to {MAX_USERNAME_LENGTH} characters",
        )
    # set_username only updates an existing row, so make sure the profile exists first
    await db.ensure_profile(user.id, user.email)
    try:
        profile = await db.set_username(user.id, username)
    except UsernameTaken as error:
        raise HTTPException(status.HTTP_409_CONFLICT, "That username is already taken") from error
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Profile not found")
    return ProfileRecord.model_validate(profile)
