from enum import StrEnum


class HandoverState(StrEnum):
    # 资料/筛查/签核尚未集齐，交接单不开放
    PENDING = "pending"
    # 三样对得上，交接单开放
    OPEN = "open"
    # 同站同类同号出现内容冲突，已开放的交接单回退待核
    REVIEW = "review"


class IngestKind(StrEnum):
    DATA = "data"
    SCREEN = "screen"
    SIGN = "sign"
