from fastapi import APIRouter, Depends, Query

from src.config.resources import engine
from src.controllers.access import identity, operator
from src.schemas.dr import (
    DrBatchInput,
    DrConflictEntry,
    DrHandoverEntry,
    DrIngestResult,
    DrRecordEntry,
)
from src.services import dr

router = APIRouter(prefix="/dr", tags=["DisasterRecovery"])


@router.get("/handovers", response_model=list[DrHandoverEntry], dependencies=[Depends(identity)])
def handovers():
    with engine.connect() as db:
        return dr.list_handovers(db)


@router.get("/records", response_model=list[DrRecordEntry], dependencies=[Depends(identity)])
def records(station: str | None = Query(default=None), kind: str | None = Query(default=None)):
    with engine.connect() as db:
        return dr.list_records(db, station=station, kind=kind)


@router.get("/conflicts", response_model=list[DrConflictEntry], dependencies=[Depends(identity)])
def conflicts():
    with engine.connect() as db:
        return dr.list_conflicts(db)


@router.post("/ingest", response_model=DrIngestResult, status_code=202)
def ingest(batch: DrBatchInput, user=Depends(operator)):
    with engine.begin() as db:
        return dr.ingest(db, batch, user["username"])
