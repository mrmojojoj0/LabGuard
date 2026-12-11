from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class TerminalClientEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: UUID
    event: Literal["started", "output", "closed", "failed"]
    data: str | None = Field(default=None, max_length=12_288)
    identity: str | None = Field(default=None, max_length=128)
    execution_mode: Literal["CURRENT", "ELEVATED"] | None = None
    pid: int | None = Field(default=None, ge=1, le=4_294_967_295)
    error_code: str | None = Field(default=None, pattern=r"^terminal_[a-z_]{1,48}$")
    exit_code: int | None = Field(default=None, ge=-32_768, le=32_767)

    @model_validator(mode="after")
    def validate_event_fields(self):
        if self.event == "started" and not self.identity:
            raise ValueError("started terminal events require an identity")
        if self.event == "started" and self.execution_mode is None:
            raise ValueError("started terminal events require an execution mode")
        if self.event == "output" and not self.data:
            raise ValueError("output terminal events require data")
        if self.event == "failed" and not self.error_code:
            raise ValueError("failed terminal events require an error code")
        if self.event != "output" and self.data is not None:
            raise ValueError("data is valid only for output terminal events")
        if self.event != "started" and self.identity is not None:
            raise ValueError("identity is valid only for started terminal events")
        if self.event != "started" and self.execution_mode is not None:
            raise ValueError("execution_mode is valid only for started terminal events")
        if self.event != "started" and self.pid is not None:
            raise ValueError("pid is valid only for started terminal events")
        if self.event != "failed" and self.error_code is not None:
            raise ValueError("error_code is valid only for failed terminal events")
        if self.event != "closed" and self.exit_code is not None:
            raise ValueError("exit_code is valid only for closed terminal events")
        return self
