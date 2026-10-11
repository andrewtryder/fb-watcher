# app/models.py
from pydantic import BaseModel, Field

MAX_BULK_DELETE_IDS = 500


class BulkDeleteRequest(BaseModel):
    ids: list[int] = Field(max_length=MAX_BULK_DELETE_IDS)
