# app/models.py
from pydantic import BaseModel

class BulkDeleteRequest(BaseModel):
    ids: list[int]
