from sqlalchemy import JSON, BigInteger, Column, Integer, String, Table, UniqueConstraint, Index
from .base import metadata


# 接回的三类备份记录：资料(data)、筛查(screen)、签核(sign)。
# 同一站点同一类别同一业务单号唯一；重复送达靠唯一约束去重，绝不重复入库。
dr_records = Table(
    "dr_records", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("station", String(48), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("doc_no", String(64), nullable=False),
    # 所属交接单号；三类记录靠它聚合到同一张交接单。
    Column("handover_no", String(64), nullable=False),
    # 内容指纹，用于判断同站同类同号是否出现不同内容
    Column("content_hash", String(64), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("source_batch", String(64), nullable=False),
    Column("actor", String(48), nullable=False),
    Column("created_at", BigInteger, nullable=False),
    UniqueConstraint("station", "kind", "doc_no", name="uq_dr_record_identity"),
    Index("ix_dr_record_lookup", "station", "kind", "doc_no"),
    Index("ix_dr_record_handover", "station", "handover_no"),
)


# 冲突登记：同站同类同号收到不同内容时记一条，牵连交接单转待核。
dr_conflicts = Table(
    "dr_conflicts", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("station", String(48), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("doc_no", String(64), nullable=False),
    Column("existing_hash", String(64), nullable=False),
    Column("incoming_hash", String(64), nullable=False),
    Column("source_batch", String(64), nullable=False),
    Column("created_at", BigInteger, nullable=False),
    Index("ix_dr_conflict_identity", "station", "kind", "doc_no"),
)


# 同步位点：按 (站点, 备份流) 记录已处理到的最大游标，中断重传时据此接续、去重。
dr_sync_cursors = Table(
    "dr_sync_cursors", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("station", String(48), nullable=False),
    Column("stream", String(48), nullable=False),
    Column("cursor", BigInteger, nullable=False),
    Column("source_batch", String(64), nullable=False),
    Column("updated_at", BigInteger, nullable=False),
    UniqueConstraint("station", "stream", name="uq_dr_cursor_identity"),
)


# 交接单：按 (站点, 交接单号) 聚合三类记录，三样对得上才开放。
dr_handovers = Table(
    "dr_handovers", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("station", String(48), nullable=False),
    Column("handover_no", String(64), nullable=False),
    Column("state", String(16), nullable=False, index=True),
    Column("data_doc_no", String(64), nullable=True),
    Column("screen_doc_no", String(64), nullable=True),
    Column("sign_doc_no", String(64), nullable=True),
    Column("conflict_count", Integer, nullable=False, default=0),
    Column("opened_at", BigInteger, nullable=True),
    Column("updated_at", BigInteger, nullable=False),
    Column("created_at", BigInteger, nullable=False),
    UniqueConstraint("station", "handover_no", name="uq_dr_handover_identity"),
)
