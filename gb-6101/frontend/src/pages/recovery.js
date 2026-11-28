import { api } from "../api/workbench.js";
import { errorText, field } from "../components/common/fields.js";
import { empty, pageHeading, section } from "../components/common/panel.js";
import { table } from "../components/common/table.js";
import { DrKinds, DrStates } from "../constants/states.js";
import { submit } from "../hooks/submit.js";
import { el } from "../utils/dom.js";
import { time } from "../utils/format.js";

const EXAMPLE = JSON.stringify({
  source_batch: "backup-20261128-1",
  cursor: 12,
  stream: "backup",
  records: [
    {station: "YP-01", handover_no: "HO-20261128-01", kind: "data", doc_no: "D-1001", payload: {"车辆": "YP-T12"}},
    {station: "YP-01", handover_no: "HO-20261128-01", kind: "screen", doc_no: "C-1001", payload: {"决定": "放行"}},
    {station: "YP-01", handover_no: "HO-20261128-01", kind: "sign", doc_no: "G-1001", payload: {"签署": "reviewer"}},
  ],
}, null, 2);

function drStatus(value) {
  return el("span", {class: `status state-${value}`, "data-state": value}, DrStates[value] || value);
}

function resultPanel(result) {
  const hasConflict = result.conflict > 0;
  const items = [
    ["接收", result.received], ["新入库", result.inserted],
    ["重复跳过", result.duplicate], ["内容冲突", result.conflict],
  ];
  return el("div", {class: "ingest-result", "data-conflicts": String(hasConflict), "data-testid": "ingest-result"},
    el("strong", {}, hasConflict ? "本批存在内容冲突，牵连交接单已转待核" : "接回完成"),
    el("p", {}, items.map(([label, value]) => `${label} ${value}`).join("　·　")),
    result.handover
      ? el("p", {}, `交接单 ${result.handover.handover_no} 当前状态：${DrStates[result.handover.state] || result.handover.state}`)
      : null,
    result.errors?.length ? el("p", {role: "alert"}, `${result.errors.length} 条记录处理失败，可修正后重发。`) : null);
}

function handoverTable(handovers) {
  if (!handovers.length) return empty("尚无交接单。资料、筛查、签核三样对得上的批次会在此开放。");
  const rows = handovers.map(item => [
    item.station, item.handover_no, drStatus(item.state),
    item.data_doc_no ?? "—", item.screen_doc_no ?? "—", item.sign_doc_no ?? "—",
    String(item.conflict_count), time(item.updated_at),
  ]);
  return table(["站点", "交接单号", "状态", "资料单号", "筛查单号", "签核单号", "冲突数", "更新时间"],
    rows, "交接单");
}

function conflictTable(conflicts) {
  if (!conflicts.length) {
    return empty("暂无内容冲突。同站同类同号收到不同内容时会在此登记，并把牵连交接单转为待核。");
  }
  const rows = conflicts.map(c => [
    c.station, DrKinds[c.kind] || c.kind, c.doc_no,
    el("code", {}, c.existing_hash.slice(0, 12)),
    el("code", {}, c.incoming_hash.slice(0, 12)),
    c.source_batch, time(c.created_at),
  ]);
  return table(["站点", "类别", "业务单号", "原内容指纹", "新内容指纹", "来源批次", "时间"], rows, "内容冲突");
}

function metricCards(handovers, conflicts) {
  return [["交接单", handovers.length], ["已开放", handovers.filter(h => h.state === "open").length],
    ["待核", handovers.filter(h => h.state === "review").length], ["冲突登记", conflicts.length]]
    .map(([label, value]) => el("div", {}, el("dt", {}, label), el("dd", {}, String(value))));
}

function ingestForm(refresh) {
  const form = el("form", {class: "ingest-form", id: "dr-ingest-form"},
    el("div", {class: "ingest-meta"},
      field("备份批次号", el("input", {name: "source_batch", required: true, minlength: 1, maxlength: 64,
        value: "backup-20261128-1"})),
      field("同步位点（可选，中断接续）", el("input", {name: "cursor", type: "number", min: 0, placeholder: "如 12"})),
      field("备份流", el("input", {name: "stream", maxlength: 48, value: "backup"}))),
    field("接回批次（资料/筛查/签核可乱序、可重复）",
      el("textarea", {name: "batch", spellcheck: "false", required: true, rows: 14}, EXAMPLE)),
    el("button", {type: "submit"}, "接收入库"), errorText());
  const resultHost = el("div", {class: "stack"});
  submit(form, async values => {
    let body;
    try {
      body = JSON.parse(values.get("batch"));
    } catch {
      throw new Error("批次 JSON 无法解析，请检查括号、引号和逗号");
    }
    body.source_batch = values.get("source_batch") || body.source_batch;
    body.stream = values.get("stream") || body.stream || "backup";
    const cursorRaw = values.get("cursor");
    body.cursor = cursorRaw ? Number(cursorRaw) : body.cursor ?? null;
    const result = await api.drIngest(body);
    resultHost.replaceChildren(resultPanel(result));
    // 局部刷新交接单、冲突与计数，不重渲染整页，保留表单与本次反馈。
    await refresh();
  });
  return el("div", {class: "stack"}, form, resultHost);
}

export async function recoveryPage(config, user) {
  const isOperator = user.role === "operator";
  let [handovers, conflicts] = await Promise.all([api.drHandovers(), api.drConflicts()]);

  const metricHost = el("dl", {class: "metrics recovery-metrics"}, ...metricCards(handovers, conflicts));
  const handoverHost = el("div", {}, handoverTable(handovers));
  const conflictHost = el("div", {}, conflictTable(conflicts));

  async function refresh() {
    [handovers, conflicts] = await Promise.all([api.drHandovers(), api.drConflicts()]);
    metricHost.replaceChildren(...metricCards(handovers, conflicts));
    handoverHost.replaceChildren(handoverTable(handovers));
    conflictHost.replaceChildren(conflictTable(conflicts));
  }

  return el("div", {class: "page recovery"},
    pageHeading(config.modules[4], "站点故障后从备份接回：乱序去重、冲突待核、中断接续"),
    metricHost,
    section("交接单（三样对得上才开放）", handoverHost),
    isOperator
      ? section("接回备份批次", ingestForm(refresh))
      : section("接回备份批次", empty("仅资料操作员可接收入库，当前账号可查看交接单与冲突。")),
    section("内容冲突待核", conflictHost));
}
