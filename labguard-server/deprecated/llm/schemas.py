"""Pydantic schemas used only by the archived LLM software-command feature."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator


class SoftwareCommandPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: StrictStr = Field(min_length=4, max_length=1000)


class SoftwareCommandIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["INSTALL", "UNINSTALL"]
    software_name: StrictStr = Field(min_length=1, max_length=256)
    target_devices: list[StrictStr] = Field(default_factory=list, max_length=50)
    target_rooms: list[StrictStr] = Field(default_factory=list, max_length=20)
    version: StrictStr | None = Field(default=None, max_length=128)
    installation_scope: Literal["MACHINE", "USER"] = "MACHINE"

    @model_validator(mode="after")
    def has_targets(self):
        if not self.target_devices and not self.target_rooms:
            raise ValueError("at least one explicit device or room target is required")
        return self
