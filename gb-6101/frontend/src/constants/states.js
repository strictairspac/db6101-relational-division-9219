export const States = Object.freeze({
  queued: "等待执行", done: "已完成", failed: "执行失败",
});

export const Actions = Object.freeze({
  create_case: "登记资料", enqueue: "提交执行", done: "执行完成", failed: "执行失败", review: "复核签署",
  dr_ingest: "接回备份", dr_conflict: "接回冲突",
});

// 备用台交接单状态
export const DrStates = Object.freeze({
  pending: "待开放", open: "已开放", review: "待核",
});

export const DrKinds = Object.freeze({
  data: "资料", screen: "筛查", sign: "签核",
});
