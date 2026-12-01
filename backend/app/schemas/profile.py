"""
Profile API shapes: the current user's profile and the request to set a custom username
"""

from pydantic import BaseModel, ConfigDict

# Matches the check constraint on profiles.username in schema.sql and DocumentDB.set_username
MIN_USERNAME_LENGTH = 3
MAX_USERNAME_LENGTH = 30


class ProfileRecord(BaseModel):
    # Built straight from a Profile: ProfileRecord.model_validate(profile)
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str | None
    # None until the user picks one; the header then shows the Google name
    username: str | None


class UsernameInput(BaseModel):
    # Length is checked in the route, so a bad name gets a plain message the UI can show
    username: str
