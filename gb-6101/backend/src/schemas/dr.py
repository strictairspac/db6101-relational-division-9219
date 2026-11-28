from pydantic import BaseModel, Field, field_validator

from src.constants.dr_state import IngestKind
from src.utils.serial import canonical_json


class DrRecordInput(BaseModel):
    station: str = Field(min_length=1, max_length=48)
    handover_no: str = Field(min_length=1, max_length=64)
    kind: IngestKind
    doc_no: str = Field(min_length=1, max_length=64)
    payload: dict

    @field_validator("station", "handover_no", "doc_no")
    @classmethod
    def non_blank(cls, value):
        if not value.strip():
            raise ValueError("标识不能为空")
        return value.strip()

    @field_validator("payload")
    @classmethod
    def sized(cls, payload):
        if len(canonical_json(payload)) > 200_000:
            raise ValueError("单条备份内容不能超过 200 KB")
        return payload


class DrBatchInput(BaseModel):
    source_batch: str = Field(min_length=1, max_length=64)
    # 可选的同步位点，用于中断后接续；同一站点+流只增不减。
    cursor: int | None = Field(default=None, ge=0)
    stream: str = Field(default="backup", max_length=48)
    records: list[DrRecordInput] = Field(min_length=1, max_length=1000)

    @field_validator("source_batch", "stream")
    @classmethod
    def non_blank(cls, value):
        if not value.strip():
            raise ValueError("批次标识不能为空")
        return value.strip()


class DrHandoverEntry(BaseModel):
    id: int
    station: str
    handover_no: str
    state: str
    data_doc_no: str | None
    screen_doc_no: str | None
    sign_doc_no: str | None
    conflict_count: int
    opened_at: int | None
    updated_at: int
    created_at: int


class DrRecordEntry(BaseModel):
    id: int
    station: str
    kind: str
    doc_no: str
    handover_no: str
    content_hash: str
    source_batch: str
    actor: str
    created_at: int


class DrConflictEntry(BaseModel):
    id: int
    station: str
    kind: str
    doc_no: str
    existing_hash: str
    incoming_hash: str
    source_batch: str
    created_at: int


class DrIngestResult(BaseModel):
    received: int
    inserted: int
    duplicate: int
    conflict: int
    cursor: int | None
    handover: DrHandoverEntry | None = None
    errors: list[dict] = []
