"""备用台接回：服务层业务规则测试（SQLite 内存库，不依赖 docker）。"""
import os
import sys

import pytest
from sqlalchemy import create_engine, select

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from migrations.v001_workbench import upgrade  # noqa: E402
from src.constants.dr_state import HandoverState, IngestKind  # noqa: E402
from src.models.dr import dr_handovers, dr_records  # noqa: E402
from src.schemas.dr import DrBatchInput, DrRecordInput  # noqa: E402
from src.services import dr as dr_service  # noqa: E402


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        upgrade(conn)
    yield engine
    engine.dispose()


def rec(station, kind, doc_no, handover_no, payload):
    return DrRecordInput(
        station=station, kind=kind, doc_no=doc_no, handover_no=handover_no, payload=payload
    )


def batch(records, source_batch="B1", cursor=None, stream="backup"):
    return DrBatchInput(source_batch=source_batch, cursor=cursor, stream=stream, records=records)


def handover_by_no(engine, station, no):
    with engine.connect() as conn:
        row = conn.execute(
            select(dr_handovers).where(
                dr_handovers.c.station == station, dr_handovers.c.handover_no == no
            )
        ).mappings().first()
        return dict(row) if row else None


def test_out_of_order_then_opens_when_all_three_match(db):
    """资料、筛查、签核乱序送达：三样对得上才开放，此前保持待开放。"""
    eng = db
    with eng.begin() as conn:
        r1 = dr_service.ingest(conn, batch([
            rec("S1", IngestKind.DATA, "D-1", "H-1", {"v": 1}),
        ]), "op")
    assert r1["inserted"] == 1
    h = handover_by_no(eng, "S1", "H-1")
    assert h["state"] == HandoverState.PENDING

    with eng.begin() as conn:
        dr_service.ingest(conn, batch([
            rec("S1", IngestKind.SIGN, "G-1", "H-1", {"ok": True}),
        ]), "op")
    h = handover_by_no(eng, "S1", "H-1")
    assert h["state"] == HandoverState.PENDING  # 仍缺筛查

    with eng.begin() as conn:
        out = dr_service.ingest(conn, batch([
            rec("S1", IngestKind.SCREEN, "C-1", "H-1", {"pass": True}),
        ]), "op")
    h = handover_by_no(eng, "S1", "H-1")
    assert h["state"] == HandoverState.OPEN
    assert h["data_doc_no"] == "D-1"
    assert h["screen_doc_no"] == "C-1"
    assert h["sign_doc_no"] == "G-1"
    assert h["opened_at"] is not None
    assert out["handover"]["state"] == HandoverState.OPEN


def test_same_doc_no_different_stations_do_not_collide(db):
    """不同站单号会撞：站点+类别+单号才是自然键，两站各自独立成单。"""
    eng = db
    make_three = lambda station: [  # noqa: E731
        rec(station, IngestKind.DATA, "DOC", f"HO-{station}", {"a": 1}),
        rec(station, IngestKind.SCREEN, "DOC", f"HO-{station}", {"a": 1}),
        rec(station, IngestKind.SIGN, "DOC", f"HO-{station}", {"a": 1}),
    ]
    with eng.begin() as conn:
        dr_service.ingest(conn, batch(make_three("S1")), "op")
        dr_service.ingest(conn, batch(make_three("S2")), "op")
    assert handover_by_no(eng, "S1", "HO-S1")["state"] == HandoverState.OPEN
    assert handover_by_no(eng, "S2", "HO-S2")["state"] == HandoverState.OPEN
    with eng.connect() as conn:
        rows = conn.execute(
            select(dr_records).where(dr_records.c.doc_no == "DOC")
        ).mappings().all()
    assert len(rows) == 6  # 同号 DOC 在两站各 3 条，互不覆盖


def test_duplicate_retry_and_overlapping_batch_not_reinserted(db):
    """重试与重叠备份：相同内容不重复入库，计数标为 duplicate。"""
    eng = db
    payload = {"v": 9}
    record = rec("S1", IngestKind.DATA, "D-9", "H-9", payload)
    with eng.begin() as conn:
        first = dr_service.ingest(conn, batch([record], source_batch="B1"), "op")
    assert first["inserted"] == 1 and first["duplicate"] == 0

    # 整批重发（模拟重试 / 重叠备份）
    with eng.begin() as conn:
        again = dr_service.ingest(conn, batch([record], source_batch="B1-retry"), "op")
    assert again["inserted"] == 0 and again["duplicate"] == 1

    with eng.connect() as conn:
        rows = conn.execute(
            select(dr_records).where(dr_records.c.doc_no == "D-9")
        ).mappings().all()
    assert len(rows) == 1  # 物理上只有一条


def test_conflict_reverts_open_handover_to_review(db):
    """同站同类同号内容不同：已开放的交接单转待核，并登记冲突。"""
    eng = db
    with eng.begin() as conn:
        dr_service.ingest(conn, batch([
            rec("S3", IngestKind.DATA, "D-3", "H-3", {"v": 1}),
            rec("S3", IngestKind.SCREEN, "C-3", "H-3", {"v": 1}),
            rec("S3", IngestKind.SIGN, "G-3", "H-3", {"v": 1}),
        ]), "op")
    assert handover_by_no(eng, "S3", "H-3")["state"] == HandoverState.OPEN

    with eng.begin() as conn:
        out = dr_service.ingest(conn, batch([
            rec("S3", IngestKind.DATA, "D-3", "H-3", {"v": 2}),  # 同号不同内容
        ], source_batch="B2"), "op")
    assert out["conflict"] == 1
    h = handover_by_no(eng, "S3", "H-3")
    assert h["state"] == HandoverState.REVIEW
    assert h["conflict_count"] >= 1
    assert h["opened_at"] is None

    with eng.connect() as conn:
        conflicts = dr_service.list_conflicts(conn)
    assert any(c["doc_no"] == "D-3" and c["station"] == "S3" for c in conflicts)


def test_resume_after_interruption_continues_and_dedupes(db):
    """接收中断后接续：前半已入库，重发整批时已入库的判重、缺失的补入。"""
    eng = db
    first_half = [rec("S4", IngestKind.DATA, "D-4", "H-4", {"x": 1})]
    second_half = [
        rec("S4", IngestKind.SCREEN, "C-4", "H-4", {"x": 1}),
        rec("S4", IngestKind.SIGN, "G-4", "H-4", {"x": 1}),
    ]
    with eng.begin() as conn:
        dr_service.ingest(conn, batch(first_half, cursor=1), "op")
    # 模拟从中断位点重发完整批次（含已送达的第一条）
    with eng.begin() as conn:
        out = dr_service.ingest(conn, batch(first_half + second_half, cursor=3), "op")
    assert out["duplicate"] == 1
    assert out["inserted"] == 2
    assert handover_by_no(eng, "S4", "H-4")["state"] == HandoverState.OPEN
    with eng.connect() as conn:
        cursor = dr_service.get_cursor(conn, "S4", "backup")
    assert cursor["cursor"] == 3


def test_conflict_only_on_content_not_station_collision(db):
    """跨站同号不算冲突；仅同站同类同号且 hash 不同才算。"""
    eng = db
    with eng.begin() as conn:
        out = dr_service.ingest(conn, batch([
            rec("SA", IngestKind.DATA, "N", "HA", {"v": 1}),
            rec("SB", IngestKind.DATA, "N", "HB", {"v": 2}),  # 不同站，内容不同也不冲突
        ]), "op")
    assert out["conflict"] == 0 and out["inserted"] == 2
    with eng.connect() as conn:
        assert dr_service.list_conflicts(conn) == []


def test_repeated_conflict_does_not_duplicate_original(db):
    """多次送达同一冲突内容：原记录保留不被覆盖，冲突累计但记录仍只有一条。"""
    eng = db
    with eng.begin() as conn:
        dr_service.ingest(conn, batch([
            rec("S5", IngestKind.DATA, "D-5", "H-5", {"v": 1}),
        ]), "op")
        dr_service.ingest(conn, batch([
            rec("S5", IngestKind.DATA, "D-5", "H-5", {"v": 2}),
        ], source_batch="B2"), "op")
        # 再来一次相同的冲突内容
        out = dr_service.ingest(conn, batch([
            rec("S5", IngestKind.DATA, "D-5", "H-5", {"v": 2}),
        ], source_batch="B3"), "op")
    assert out["conflict"] == 1
    with eng.connect() as conn:
        rows = conn.execute(
            select(dr_records).where(dr_records.c.doc_no == "D-5")
        ).mappings().all()
    assert len(rows) == 1  # 原始记录未被覆盖、未新增


def test_review_state_is_sticky_until_conflict_cleared(db):
    """待核具有粘性：冲突未消除前，后续重复/补录不会让交接单自动回到开放。"""
    eng = db
    with eng.begin() as conn:
        dr_service.ingest(conn, batch([
            rec("S6", IngestKind.DATA, "D-6", "H-6", {"v": 1}),
            rec("S6", IngestKind.SCREEN, "C-6", "H-6", {"v": 1}),
            rec("S6", IngestKind.SIGN, "G-6", "H-6", {"v": 1}),
        ]), "op")
        # 制造冲突 -> 待核
        dr_service.ingest(conn, batch([
            rec("S6", IngestKind.SCREEN, "C-6", "H-6", {"v": 9}),
        ], source_batch="B2"), "op")
    assert handover_by_no(eng, "S6", "H-6")["state"] == HandoverState.REVIEW

    # 再次送达其它两类的相同内容（重复），状态仍应为待核，不得自动开放
    with eng.begin() as conn:
        out = dr_service.ingest(conn, batch([
            rec("S6", IngestKind.DATA, "D-6", "H-6", {"v": 1}),
            rec("S6", IngestKind.SIGN, "G-6", "H-6", {"v": 1}),
        ], source_batch="B3"), "op")
    assert out["duplicate"] == 2
    assert handover_by_no(eng, "S6", "H-6")["state"] == HandoverState.REVIEW


def test_partial_batch_still_pending_and_cursor_advances(db):
    """批次只含部分类别时交接单保持待开放；游标按流推进。"""
    eng = db
    with eng.begin() as conn:
        out = dr_service.ingest(conn, batch([
            rec("S7", IngestKind.DATA, "D-7", "H-7", {}),
        ], cursor=5, stream="tape-1"), "op")
    assert handover_by_no(eng, "S7", "H-7")["state"] == HandoverState.PENDING
    with eng.connect() as conn:
        assert dr_service.get_cursor(conn, "S7", "tape-1")["cursor"] == 5
        # 不同流各自独立
        assert dr_service.get_cursor(conn, "S7", "other-stream") is None


def test_one_bad_record_does_not_poison_the_rest(db, monkeypatch):
    """单条处理失败被隔离，同批后续记录照常入库，外层事务保持健康。"""
    eng = db
    real_upsert = dr_service._upsert_record
    calls = {"n": 0}

    def flaky(conn, item, source_batch, actor):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated storage hiccup")
        return real_upsert(conn, item, source_batch, actor)

    monkeypatch.setattr(dr_service, "_upsert_record", flaky)
    with eng.begin() as conn:
        out = dr_service.ingest(conn, batch([
            rec("S8", IngestKind.DATA, "D-8", "H-8", {"v": 1}),
            rec("S8", IngestKind.SCREEN, "C-8", "H-8", {"v": 1}),
            rec("S8", IngestKind.SIGN, "G-8", "H-8", {"v": 1}),
        ]), "op")
    # 第一条失败被记录，后两条成功；三样齐（第一条其实未入库，故仍待开放）
    assert len(out["errors"]) == 1
    assert out["inserted"] == 2
    monkeypatch.undo()
    # 重发完整批次：第一条补入，另两条判重，最终开放
    with eng.begin() as conn:
        retry = dr_service.ingest(conn, batch([
            rec("S8", IngestKind.DATA, "D-8", "H-8", {"v": 1}),
            rec("S8", IngestKind.SCREEN, "C-8", "H-8", {"v": 1}),
            rec("S8", IngestKind.SIGN, "G-8", "H-8", {"v": 1}),
        ], source_batch="B-retry"), "op")
    assert retry["inserted"] == 1 and retry["duplicate"] == 2 and not retry["errors"]
    assert handover_by_no(eng, "S8", "H-8")["state"] == HandoverState.OPEN
