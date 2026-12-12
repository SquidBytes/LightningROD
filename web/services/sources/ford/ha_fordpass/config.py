"""Per-source config schema for ha_fordpass.

The home_* keys stay in app_settings as global settings and do not belong here.
"""

from pydantic import BaseModel, Field, field_validator


class HAFordpassConfig(BaseModel):
    ha_url: str = Field(min_length=1)
    ha_token: str = Field(min_length=1)

    @field_validator("ha_url")
    @classmethod
    def strip_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")
