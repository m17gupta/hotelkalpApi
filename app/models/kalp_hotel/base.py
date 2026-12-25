from datetime import datetime, UTC
from pydantic import BaseModel, Field


class KalpHotelTimestampDocument(BaseModel):
    model_config = {"populate_by_name": True}

    id: str = Field(default="", validation_alias="id")
    is_test: bool = Field(default=False, alias="isTest")
    sample_data: bool = Field(default=False, alias="sampleData")
    seed_batch_id: str | None = Field(default=None, alias="seedBatchId")
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC), alias="createdAt")
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC), alias="updatedAt")
