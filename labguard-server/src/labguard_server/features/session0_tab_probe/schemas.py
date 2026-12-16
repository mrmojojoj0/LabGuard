from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


ProbeError = Literal[
    "windows_only",
    "session_detection_failed",
    "not_session_0",
    "not_local_system",
    "send_input_incomplete",
    "probe_error",
]


class Session0TabProbeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    session_id: int = Field(ge=-1, le=65535, strict=True)
    status: Literal["SUCCEEDED", "FAILED"]
    send_input_count: int = Field(ge=0, le=2, strict=True)
    error_code: ProbeError | None

    @model_validator(mode="after")
    def validate_outcome(self):
        if self.status == "SUCCEEDED":
            if (self.session_id != 0 or self.send_input_count != 2
                    or self.error_code is not None):
                raise ValueError("Successful probe must report two accepted Tab events in Session 0")
        elif self.error_code is None:
            raise ValueError("Failed probe must include a bounded error code")
        return self
