"""备用台接回：HTTP 端到端测试（FastAPI TestClient + SQLite 文件库）。"""
from tests_dr.conftest import make_record


def _batch(records, source_batch="B1", cursor=None, stream="backup"):
    return {"source_batch": source_batch, "cursor": cursor, "stream": stream, "records": records}


def _three(station, handover, payload=None):
    payload = payload or {"v": 1}
    return [
        make_record(station, "data", f"D-{handover}", handover, payload),
        make_record(station, "screen", f"C-{handover}", handover, payload),
        make_record(station, "sign", f"G-{handover}", handover, payload),
    ]


def test_requires_authentication(client):
    assert client.get("/dr/handovers").status_code == 401
    assert client.post("/dr/ingest", json=_batch([])).status_code in (401, 422)


def test_only_operator_can_ingest(client, auth):
    body = _batch([make_record("A1", "data", "D1", "H1", {})])
    # 复核员 / 观察员无权接回
    for role in ("reviewer", "viewer"):
        resp = client.post("/dr/ingest", json=body, headers=auth(role))
        assert resp.status_code == 403, resp.text
    # 读接口对任意登录角色开放
    assert client.get("/dr/handovers", headers=auth("viewer")).status_code == 200


def test_full_flow_open_then_conflict_then_review(client, auth):
    station, handover = "A2", "H-A2"
    headers = auth("operator")

    # 乱序：先到资料和签核，交接单不开放
    resp = client.post("/dr/ingest", headers=headers, json=_batch([
        make_record(station, "data", f"D-{handover}", handover, {"v": 1}),
        make_record(station, "sign", f"G-{handover}", handover, {"v": 1}),
    ], cursor=2))
    assert resp.status_code == 202
    pending = client.get(
        "/dr/handovers", headers=auth("reviewer")
    ).json()
    target = next(h for h in pending if h["handover_no"] == handover)
    assert target["state"] == "pending"

    # 补齐筛查后开放
    resp = client.post("/dr/ingest", headers=headers, json=_batch([
        make_record(station, "screen", f"C-{handover}", handover, {"v": 1}),
    ], cursor=3))
    assert resp.json()["handover"]["state"] == "open"

    # 重试整批：全部判重，不重复入库
    retry = client.post("/dr/ingest", headers=headers, json=_batch(
        _three(station, handover), source_batch="B-retry", cursor=3
    )).json()
    assert retry["inserted"] == 0 and retry["duplicate"] == 3
    records = client.get("/dr/records", headers=headers,
                         params={"station": station}).json()
    assert len(records) == 3

    # 同站同类同号不同内容：开放的交接单转待核
    conflict = client.post("/dr/ingest", headers=headers, json=_batch([
        make_record(station, "data", f"D-{handover}", handover, {"v": 999}),
    ], source_batch="B-conflict")).json()
    assert conflict["conflict"] == 1
    target = next(
        h for h in client.get("/dr/handovers", headers=headers).json()
        if h["handover_no"] == handover
    )
    assert target["state"] == "review" and target["conflict_count"] >= 1

    conflicts = client.get("/dr/conflicts", headers=headers).json()
    assert any(c["doc_no"] == f"D-{handover}" and c["station"] == station for c in conflicts)


def test_cross_station_same_doc_no_independent(client, auth):
    headers = auth("operator")
    for station in ("A3", "A4"):
        resp = client.post("/dr/ingest", headers=headers, json=_batch(
            _three(station, f"H-{station}")
        ))
        assert resp.json()["handover"]["state"] == "open"
    # 两个站都用相同单号 DOC 也不冲突
    handovers = client.get("/dr/handovers", headers=headers).json()
    opened = {h["station"]: h["state"] for h in handovers if h["station"] in ("A3", "A4")}
    assert opened == {"A3": "open", "A4": "open"}


def test_validation_rejects_bad_kind_and_empty_batch(client, auth):
    headers = auth("operator")
    bad_kind = _batch([make_record("A5", "bogus", "D", "H", {})])
    assert client.post("/dr/ingest", headers=headers, json=bad_kind).status_code == 422
    assert client.post("/dr/ingest", headers=headers, json=_batch([])).status_code == 422


def test_workbench_config_exposes_recovery_module(client):
    config = client.get("/workbench").json()
    assert config["modules"][4] == "备用台接回"
    assert len(config["modules"]) == 5


def test_records_and_cursor_endpoints(client, auth):
    headers = auth("operator")
    client.post("/dr/ingest", headers=headers, json=_batch([
        make_record("A6", "data", "D-A6", "H-A6", {"k": "v"}),
    ], cursor=7, stream="tape"))
    # 按站点/类别过滤
    by_station = client.get("/dr/records", headers=headers, params={"station": "A6"}).json()
    assert len(by_station) == 1 and by_station[0]["kind"] == "data"
    by_kind = client.get("/dr/records", headers=headers, params={"kind": "screen"}).json()
    assert all(r["kind"] == "screen" for r in by_kind)
    # 交接单尚缺两类，处于待开放
    handover = next(
        h for h in client.get("/dr/handovers", headers=headers).json()
        if h["handover_no"] == "H-A6"
    )
    assert handover["state"] == "pending"
