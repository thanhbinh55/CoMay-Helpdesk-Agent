from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Text = Annotated[str, Field(min_length=1)]
OrderId = Annotated[str, Field(pattern=r"^GM[0-9]{4}$")]
Sku = Annotated[str, Field(pattern=r"^[A-Z]{2}[0-9]{2}$")]
ChunkId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*#[1-9][0-9]*$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
