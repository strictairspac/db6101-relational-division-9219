import logging
from time import time

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError

from src.constants.dr_state import HandoverState, IngestKind
from src.models.dr import dr_conflicts, dr_handovers, dr_records, dr_sync_cursors
from src.utils.serial import content_digest
from .audit import record

logger = logging.getLogger(__name__)


def _handover_doc_fields():
    return ("data_doc_no", "screen_doc_no", "sign_doc_no")


def get_handover(db, handover_id):
    row = db.execute(
        select(dr_handovers).where(dr_handovers.c.id == handover_id)
    ).mappings().first()
    if row is None:
        raise HTTPException(404, "交接单不存在")
    return dict(row)


def list_handovers(db):
    return [
        dict(row)
        for row in db.execute(
            select(dr_handovers).order_by(dr_handovers.c.id.desc()).limit(200)
        ).mappings()
    ]


def list_records(db, station=None, kind=None):
    query = select(dr_records)
    conditions = []
    if station:
        conditions.append(dr_records.c.station == station)
    if kind:
        conditions.append(dr_records.c.kind == kind)
    if conditions:
        query = query.where(and_(*conditions))
    return [
        dict(row)
        for row in db.execute(query.order_by(dr_records.c.id.desc()).limit(500)).mappings()
    ]


def list_conflicts(db):
    return [
        dict(row)
        for row in db.execute(
            select(dr_conflicts).order_by(dr_conflicts.c.id.desc()).limit(200)
        ).mappings()
    ]


def get_cursor(db, station, stream):
    row = db.execute(
        select(dr_sync_cursors).where(
            dr_sync_cursors.c.station == station,
            dr_sync_cursors.c.stream == stream,
        )
    ).mappings().first()
    return dict(row) if row else None


def _advance_cursor(db, batch, stations):
    """每个站点/流只保留最大游标，保证中断重传时从上次位点接续且不重复。"""
    if batch.cursor is None:
        return
    now = int(time())
    for station in stations:
        existing = get_cursor(db, station, batch.stream)
        if existing is None:
            db.execute(
                dr_sync_cursors.insert().values(
                    station=station,
                    stream=batch.stream,
                    cursor=batch.cursor,
                    source_batch=batch.source_batch,
                    updated_at=now,
                )
            )
        elif batch.cursor > existing["cursor"]:
            db.execute(
                dr_sync_cursors.update()
                .where(dr_sync_cursors.c.id == existing["id"])
                .values(cursor=batch.cursor, source_batch=batch.source_batch, updated_at=now)
            )


def _conflict_count(db, station, handover_no):
    # 该交接单三类业务单号上累计的不同内容冲突数。
    rows = db.execute(
        select(dr_records.c.kind, dr_records.c.doc_no).where(
            dr_records.c.station == station,
            dr_records.c.handover_no == handover_no,
        )
    ).mappings().all()
    if not rows:
        return 0
    conditions = [
        and_(
            dr_conflicts.c.station == station,
            dr_conflicts.c.kind == row["kind"],
            dr_conflicts.c.doc_no == row["doc_no"],
        )
        for row in rows
    ]
    return db.execute(
        select(func.count())
        .select_from(dr_conflicts)
        .where(or_(*conditions))
    ).scalar_one()


def _recompute_handover(db, station, handover_no):
    """按当前已入库记录与冲突，重算交接单状态。三样对得上且无冲突才开放。"""
    records = db.execute(
        select(dr_records).where(
            dr_records.c.station == station,
            dr_records.c.handover_no == handover_no,
        )
    ).mappings().all()

    by_kind = {}
    for row in records:
        # 同一类别只保留最新一条（自然键唯一，理论上每类一条）。
        by_kind[row["kind"]] = row["doc_no"]

    now = int(time())
    values = {
        "station": station,
        "handover_no": handover_no,
        "data_doc_no": by_kind.get(IngestKind.DATA.value),
        "screen_doc_no": by_kind.get(IngestKind.SCREEN.value),
        "sign_doc_no": by_kind.get(IngestKind.SIGN.value),
        "updated_at": now,
    }
    complete = all(values[field] is not None for field in _handover_doc_fields())
    conflict_count = _conflict_count(db, station, handover_no)
    values["conflict_count"] = conflict_count

    existing = db.execute(
        select(dr_handovers).where(
            dr_handovers.c.station == station,
            dr_handovers.c.handover_no == handover_no,
        )
    ).mappings().first()

    if not complete:
        # 三样未集齐：保持/回到待核前的待开放状态。
        target_state = HandoverState.PENDING
    elif conflict_count > 0:
        # 三样齐但有冲突：即使曾开放也转待核。
        target_state = HandoverState.REVIEW
    else:
        target_state = HandoverState.OPEN

    if existing is None:
        values["state"] = target_state
        values["opened_at"] = now if target_state == HandoverState.OPEN else None
        values["created_at"] = now
        result = db.execute(dr_handovers.insert().values(**values))
        return result.inserted_primary_key[0]

    handover_id = existing["id"]
    updates = dict(values)
    if target_state == HandoverState.OPEN and existing["state"] != HandoverState.OPEN:
        updates["opened_at"] = now
    elif target_state != HandoverState.OPEN:
        # 离开开放态后，开放时间不再代表当前有效开放。
        updates["opened_at"] = None
    updates["state"] = target_state
    db.execute(dr_handovers.update().where(dr_handovers.c.id == handover_id).values(**updates))
    return handover_id


def _upsert_record(db, item, source_batch, actor):
    """
    写入一条备份记录。
    返回 (status, handover_id)：status ∈ {inserted, duplicate, conflict}。
    自然键 (station, kind, doc_no) 保证重复送达不重复入库。
    每条记录用独立 savepoint 隔离，单条冲突/失败不影响整批与后续记录。
    """
    station, kind, doc_no = item.station, item.kind, item.doc_no
    content_hash = content_digest(item.payload)
    now = int(time())

    savepoint = db.begin_nested()
    try:
        existing = db.execute(
            select(dr_records).where(
                dr_records.c.station == station,
                dr_records.c.kind == kind.value,
                dr_records.c.doc_no == doc_no,
            )
        ).mappings().first()

        if existing is not None:
            if existing["content_hash"] == content_hash:
                # 完全相同的重复备份：回退只读 savepoint，幂等忽略，不重复入库。
                savepoint.rollback()
                handover_id = _recompute_handover(db, station, existing["handover_no"])
                return "duplicate", handover_id
            # 同站同类同号但内容不同：登记冲突，原记录保留，牵连交接单转待核。
            db.execute(
                dr_conflicts.insert().values(
                    station=station,
                    kind=kind.value,
                    doc_no=doc_no,
                    existing_hash=existing["content_hash"],
                    incoming_hash=content_hash,
                    source_batch=source_batch,
                    created_at=now,
                )
            )
            record(db, "dr_conflict", actor, "dr_record", existing["id"])
            handover_id = _recompute_handover(db, station, existing["handover_no"])
            savepoint.commit()
            return "conflict", handover_id

        result = db.execute(
            dr_records.insert().values(
                station=station,
                kind=kind.value,
                doc_no=doc_no,
                handover_no=item.handover_no,
                content_hash=content_hash,
                payload=item.payload,
                source_batch=source_batch,
                actor=actor,
                created_at=now,
            )
        )
        record_id = result.inserted_primary_key[0]
        record(db, "dr_ingest", actor, "dr_record", record_id)
        handover_id = _recompute_handover(db, station, item.handover_no)
        savepoint.commit()
        return "inserted", handover_id
    except IntegrityError:
        # 并发或重叠批次下另一事务已写入同一自然键：回退并重试比对逻辑。
        savepoint.rollback()
        return _upsert_record(db, item, source_batch, actor)
    except Exception:
        # 任何其它异常也回退到 savepoint 之前，保持外层事务健康，单条不连坐整批。
        savepoint.rollback()
        raise


def ingest(db, batch, actor):
    """
    接收一个备份批次（资料/筛查/签核可乱序、可重复、可中断重传）。
    逐条独立处理，单条失败不影响整批，支持中断后接续恢复。
    """
    counts = {"inserted": 0, "duplicate": 0, "conflict": 0}
    last_handover_id = None
    errors = []

    for index, item in enumerate(batch.records):
        try:
            status, handover_id = _upsert_record(db, item, batch.source_batch, actor)
            counts[status] += 1
            last_handover_id = handover_id
        except Exception as exc:  # noqa: BLE001 - 单条隔离，保证批次可接续
            logger.exception("DR record failed at index %s", index)
            errors.append({"index": index, "doc_no": item.doc_no, "reason": str(exc)[:200]})

    stations = {item.station for item in batch.records}
    _advance_cursor(db, batch, stations)

    handover = get_handover(db, last_handover_id) if last_handover_id else None
    return {
        "received": len(batch.records),
        "inserted": counts["inserted"],
        "duplicate": counts["duplicate"],
        "conflict": counts["conflict"],
        "cursor": batch.cursor,
        "handover": handover,
        "errors": errors,
    }
