from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SOCKET = "/run/machma-mcp-write.sock"
MAX_MESSAGE = 256 * 1024
Handle = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Identifier = Annotated[int, Field(gt=0, le=2147483647)]
Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,62}$")]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Command(StrictModel):
    action: Name
    ids: dict[Name, Identifier] = Field(default_factory=dict, max_length=4)
    fields: dict[str, Any] = Field(default_factory=dict, max_length=60)
    fields_upload: Handle | None = None
    file_upload: Handle | None = None


Commands = Annotated[list[Command], Field(min_length=1, max_length=100)]


class Batch(StrictModel):
    commands: Commands


class Approval(StrictModel):
    preview_id: Handle
    confirmation: str = Field(min_length=8, max_length=500)
    decision: Literal["confirm", "cancel"]
    test_only: bool


class Upload(StrictModel):
    filename: str = Field(pattern=r"^[^/\\\x00-\x1f]{1,140}$")
    content_base64: str = Field(min_length=1, max_length=96000)
    upload_id: Handle | None = None
    offset: int = Field(default=0, ge=0, le=5242880)


class Page(StrictModel):
    result_id: Handle
    offset: int = Field(ge=0)


class Envelope(StrictModel):
    token: str = Field(min_length=1, max_length=32768, repr=False)
    method: Literal["catalog", "view", "card", "decide", "upload", "page"]
    payload: dict[str, Any]
