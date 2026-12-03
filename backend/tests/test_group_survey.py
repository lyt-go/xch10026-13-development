"""成组复测端到端场景验收：逐条对应任务叙事中的业务断言。

运行：cd backend && .venv/bin/python -m pytest tests/ -q
（使用 httpx ASGI 直连 app，WORKBENCH_DB 由 conftest 指向临时库。）
"""
from __future__ import annotations

import math
import os
import pathlib
import socket
import subprocess
import tempfile
import time
import uuid

import httpx
import pytest


# ---------------------------------------------------------------------------
# 通用辅助
# ---------------------------------------------------------------------------

def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.fixture(scope="module")
def client():
    """启动真实 uvicorn（临时 WORKBENCH_DB），测试通过 HTTP 驱动完整场景。"""
    backend_dir = pathlib.Path(__file__).resolve().parents[1]
    tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="geotech-wf-pytest-server-"))
    db_path = tmp_dir / "workbench.sqlite3"
    log_path = tmp_dir / "uvicorn.log"
    port = _free_port()
    env = dict(os.environ, WORKBENCH_DB=str(db_path), PYTHONPATH=str(backend_dir))
    log_file = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(backend_dir / ".venv" / "bin" / "python"), "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(backend_dir), env=env,
        stdout=log_file, stderr=subprocess.STDOUT, text=True,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 40
    last_error = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            log_file.close()
            raise RuntimeError(f"uvicorn 提前退出，日志：\n{log_path.read_text(encoding='utf-8')[-3000:]}")
        try:
            health = httpx.get(base + "/api/health", timeout=2)
            if health.status_code == 200 and health.json().get("ok"):
                break
        except Exception as exc:  # 服务尚未监听
            last_error = str(exc)
        time.sleep(0.3)
    else:
        proc.terminate()
        log_file.close()
        raise RuntimeError(f"uvicorn 健康检查超时：{last_error}；日志：\n{log_path.read_text(encoding='utf-8')[-3000:]}")

    http = httpx.Client(base_url=base, timeout=30)
    try:
        yield http
    finally:
        http.close()
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()


def post(client: httpx.Client, path: str, body: dict | None = None, headers: dict | None = None) -> dict:
    r = client.post(path, json=body or {}, headers=headers)
    assert r.status_code == 200, f"POST {path} -> {r.status_code}: {r.text}"
    return r.json()


def get(client: httpx.Client, path: str, params: dict | None = None) -> dict:
    r = client.get(path, params=params)
    assert r.status_code == 200, f"GET {path} -> {r.status_code}: {r.text}"
    return r.json()


def tag() -> str:
    return uuid.uuid4().hex[:8]


def canon_world(client: httpx.Client, t: str, *, old_p2_delivered: bool = True) -> dict:
    """搭建叙事的标准世界：25 米原接件已登记、原图待审、新批次 P1/P2=28 米、P3 缺分量。"""
    project = f"复测项目-{t}"
    old_no, new_no, prof_no, batch_no = f"EG-OLD-{t}", f"EG-NEW-{t}", f"PROF-ORIG-{t}", f"B-{t}"

    created = post(client, "/api/profile-sections", {
        "profile_no": prof_no, "project": project,
        "endpoint_codes": ["P1", "P2"], "drawing_distance_m": 25,
        "editor": "剖面编辑", "status": "已提交",
    })
    pid = created["profile"]["profile_id"]

    old = post(client, "/api/endpoint-groups", {
        "group_no": old_no, "project": project, "kind": "original_intake",
        "version_label": "25米旧组", "profile_id": pid,
        "endpoints": [
            {"point_code": "P1", "x": 0, "y": 0, "delivered": True},
            {"point_code": "P2", "x": 25, "y": 0, "delivered": old_p2_delivered},
        ],
        "note": "原图采用的 25 米端点组已接件、尚未审定",
    })
    assert old["ok"], old

    batch = post(client, "/api/survey-batches", {
        "batch_no": batch_no, "project": project, "submitter": "测绘员甲",
        "points": [
            {"point_code": "P1", "坐标X": 1, "坐标Y": 0},
            {"point_code": "P2", "坐标X": 29, "坐标Y": 0},
            {"point_code": "P3", "坐标X": 12},  # 故意漏填 坐标Y
        ],
    })
    assert batch["ok"], batch

    grouped = post(client, f"/api/survey-batches/{batch_no}/approve-group", {
        "group_no": new_no, "version_label": "28米新组", "based_on_group_no": old_no,
    })
    assert grouped["ok"], grouped
    verified = post(client, f"/api/endpoint-groups/{new_no}/verify", {})
    assert verified["ok"] and verified["group"]["distance_m"] == pytest.approx(28.0)

    return {
        "tag": t, "project": project, "pid": pid, "prof_no": prof_no,
        "old_no": old_no, "new_no": new_no, "batch_no": batch_no,
        "batch": batch,
        "p3_receipt": next(r for r in batch["receipts"] if r["point_code"] == "P3"),
        "p1_receipt": next(r for r in batch["receipts"] if r["point_code"] == "P1"),
        "p2_receipt": next(r for r in batch["receipts"] if r["point_code"] == "P2"),
    }


def profile_row(client: httpx.Client, pid: int) -> dict:
    r = client.get(f"/api/profile_section/{pid}")
    assert r.status_code == 200
    return r.json()


# ---------------------------------------------------------------------------
# 1. 批量提交：逐点回执，P3 缺项只影响自己
# ---------------------------------------------------------------------------

def test_batch_returns_per_point_receipts_and_p3_needs_supplement(client):
    w = canon_world(client, tag())
    results = {p["point_code"]: p for p in w["batch"]["point_results"]}
    assert results["P1"]["ok"] is True and results["P1"]["usable"] is True
    assert (results["P1"]["x"], results["P1"]["y"]) == (1.0, 0.0)
    assert results["P2"]["ok"] is True and results["P2"]["usable"] is True
    assert (results["P2"]["x"], results["P2"]["y"]) == (29.0, 0.0)
    assert results["P3"]["ok"] is False
    assert results["P3"]["missing_fields"] == ["坐标Y"]
    assert results["P3"]["usable"] is False
    assert "补测" in results["P3"]["status_label"]

    # 测绘列表保存批次与逐点回执
    listing = get(client, "/api/survey-batches", {"project": w["project"]})
    assert listing["total"] == 1
    batch_view = listing["items"][0]
    assert batch_view["batch_no"] == w["batch_no"]
    assert len(batch_view["receipts"]) == 3
    assert batch_view["supplement_point_codes"] == ["P3"]
    assert batch_view["usable_point_codes"] == ["P1", "P2"]
    assert "P3" in batch_view["summary"] and "补测" in batch_view["summary"]

    # 逐点回执可单独查询
    p3 = get(client, "/api/survey-receipts", {"point_code": "P3", "project": w["project"]})
    assert p3["total"] == 1 and p3["items"][0]["status"] == "needs_supplement"

    # 通用测绘布点列表镜像了批次/回执字段，且每个测点只有一行
    pts = get(client, "/api/survey_point", {"所属项目": w["project"], "size": 200})
    codes = [r["测点编号"] for r in pts["items"]]
    assert sorted(codes) == ["P1", "P2", "P3"]
    p3_row = next(r for r in pts["items"] if r["测点编号"] == "P3")
    assert p3_row["批次编号"] == w["batch_no"]
    assert p3_row["回执状态"] == "缺项待补测"
    assert p3_row["缺项字段"] == "坐标Y"


# ---------------------------------------------------------------------------
# 2. 旧组分支：原剖面图审核通过实际保存 25 米与原坐标；新剖面引用旧组被拒
# ---------------------------------------------------------------------------

def test_old_group_branch_approves_25_and_new_profile_cannot_use_old_group(client):
    w = canon_world(client, tag())

    # 新建剖面试图在提交接口引用旧的 25 米端点组
    new_prof = post(client, "/api/profile-sections", {
        "profile_no": f"PROF-NEW-REFOLD-{w['tag']}", "project": w["project"],
        "endpoint_codes": ["P1", "P2"],
    })
    new_pid = new_prof["profile"]["profile_id"]
    rejected = post(client, f"/api/profile-sections/{new_pid}/submit", {"group_no": w["old_no"]})
    assert rejected["ok"] is False
    assert rejected["code"] == "old_group_forbidden_new_profile"
    assert "新建剖面" in rejected["message"] and "25" in rejected["message"]

    # 即便直接走审核接口引用旧组，同样拒绝
    rejected_review = post(client, f"/api/profile-sections/{new_pid}/review", {"group_no": w["old_no"]})
    assert rejected_review["ok"] is False
    assert rejected_review["code"] == "old_group_forbidden_new_profile"
    assert not get(client, f"/api/profile-sections/{new_pid}")["profile"]["snapshots"]

    # 原剖面从详情直接提交审核通过（默认沿用实际关联的原接件 25 米组）
    approved = post(client, f"/api/profile-sections/{w['pid']}/review", {"reviewer": "审图员甲"})
    assert approved["ok"] is True, approved
    rv = approved["review"]
    assert rv["group_no"] == w["old_no"]
    assert rv["distance_m"] == pytest.approx(25.0)
    coords = {c["point_code"]: (c["x"], c["y"]) for c in rv["coords"]}
    assert coords["P1"] == (0.0, 0.0)
    assert coords["P2"] == (25.0, 0.0)

    # 剖面行已是已审核，且通用详情能查到当时坐标/距离
    row = profile_row(client, w["pid"])
    assert row["status"] == "已审核"
    assert row["实际采用距离"] == pytest.approx(25.0)
    assert row["实际采用端点组"] == w["old_no"]

    # 旧 25 米接件记录原样保留；新 28 米组也仍在
    old_group = get(client, f"/api/endpoint-groups/{w['old_no']}")["group"]
    assert old_group["distance_m"] == pytest.approx(25.0)
    assert [(e["point_code"], e["x"], e["y"]) for e in old_group["endpoints"]] == [
        ("P1", 0.0, 0.0), ("P2", 25.0, 0.0)]
    assert any(a["profile_id"] == w["pid"] for a in old_group["approvals"])
    new_group = get(client, f"/api/endpoint-groups/{w['new_no']}")["group"]
    assert new_group["distance_m"] == pytest.approx(28.0)


# ---------------------------------------------------------------------------
# 3. 新组分支：图仍显 25 时审核失败；改距离+重新核对后保存 28
# ---------------------------------------------------------------------------

def test_new_group_branch_stale_drawing_fails_then_recheck_approves_28(client):
    w = canon_world(client, tag())

    # 图上仍是 25 米，却要求按新 28 米整套组审核 -> 必须失败
    stale = post(client, f"/api/profile-sections/{w['pid']}/review",
                 {"group_no": w["new_no"], "reviewer": "审图员乙"})
    assert stale["ok"] is False
    assert stale["code"] == "drawing_distance_mismatch"
    assert stale["details"]["drawing_distance_m"] == 25.0
    assert stale["details"]["group_distance_m"] == pytest.approx(28.0)
    assert "重新核对" in stale["message"]
    detail = get(client, f"/api/profile-sections/{w['pid']}")["profile"]
    assert detail["snapshots"] == []
    assert detail["status"] != "已审核"

    # 修正图上距离为 28
    fixed = post(client, f"/api/profile-sections/{w['pid']}/drawing-distance",
                 {"distance_m": 28})
    assert fixed["ok"] and fixed["drawing_distance_m"] == 28.0

    # 重新核对距离（新整套组）
    rechecked = post(client, f"/api/profile-sections/{w['pid']}/recheck-distance",
                     {"group_no": w["new_no"], "by": "审图员乙"})
    assert rechecked["ok"] and rechecked["recheck"]["matched"] is True
    assert rechecked["recheck"]["computed_distance_m"] == pytest.approx(28.0)

    # 再次审核 -> 保存 28 米与新坐标
    approved = post(client, f"/api/profile-sections/{w['pid']}/review",
                    {"group_no": w["new_no"], "reviewer": "审图员乙"})
    assert approved["ok"] is True, approved
    rv = approved["review"]
    assert rv["group_no"] == w["new_no"]
    assert rv["distance_m"] == pytest.approx(28.0)
    coords = {c["point_code"]: (c["x"], c["y"]) for c in rv["coords"]}
    assert coords["P1"] == (1.0, 0.0)
    assert coords["P2"] == (29.0, 0.0)

    # 原 25 米接件记录仍保留
    old_group = get(client, f"/api/endpoint-groups/{w['old_no']}")["group"]
    assert old_group["distance_m"] == pytest.approx(25.0)


def test_switch_without_recheck_is_rejected_even_if_distance_matches(client):
    """改图后未重新核对就切换新组，审核应被 distance_recheck_required 拦截。"""
    w = canon_world(client, tag())
    post(client, f"/api/profile-sections/{w['pid']}/drawing-distance", {"distance_m": 28})
    resp = post(client, f"/api/profile-sections/{w['pid']}/review", {"group_no": w["new_no"]})
    assert resp["ok"] is False
    assert resp["code"] in ("drawing_distance_mismatch", "distance_recheck_required")


# ---------------------------------------------------------------------------
# 4. 只丢一个确认：测绘端两点都交付 -> 原接件找回完整组并完成审核
# ---------------------------------------------------------------------------

def test_lost_one_confirmation_recovers_complete_group_from_intake(client):
    w = canon_world(client, tag())
    # 剖面编辑从原接件提交采用新版
    adopted = post(client, f"/api/profile-sections/{w['pid']}/adopt", {"group_no": w["new_no"]})
    assert adopted["ok"] and adopted["profile"]["adoption"]["group_no"] == w["new_no"]
    # 剖面侧只收到 P1 一个端点确认（P2 确认丢失）
    conf = post(client, f"/api/profile-sections/{w['pid']}/confirm-endpoint", {"point_code": "P1"})
    assert conf["ok"] and conf["confirmations"]["P1"]["received"] is True
    assert "P2" not in conf["confirmations"] or conf["confirmations"]["P2"].get("received") is False

    # 审核员提交原图：服务端凭测绘端两点正式交付的原接件找回完整组
    approved = post(client, f"/api/profile-sections/{w['pid']}/review", {"reviewer": "审图员甲"})
    assert approved["ok"] is True, approved
    rv = approved["review"]
    assert rv["recovered"] is True
    assert rv["recovery_source"] == w["old_no"]
    assert rv["distance_m"] == pytest.approx(25.0)
    # 不要求编辑重新提交改组：一次审核即完成


def test_second_point_not_delivered_cannot_fabricate_intake(client):
    """源端同组第二点确实没交付：明确缺同组确认，且不得补造接件。"""
    t = tag()
    project = f"缺交付项目-{t}"
    created = post(client, "/api/profile-sections", {
        "profile_no": f"PROF-BAD-{t}", "project": project,
        "endpoint_codes": ["P1", "P2"], "drawing_distance_m": 25})
    pid = created["profile"]["profile_id"]
    bad_group = f"EG-BAD-{t}"
    reg = post(client, "/api/endpoint-groups", {
        "group_no": bad_group, "project": project, "kind": "original_intake",
        "version_label": "25米组·P2未交付", "profile_id": pid,
        "endpoints": [
            {"point_code": "P1", "x": 0, "y": 0, "delivered": True},
            {"point_code": "P2", "x": 25, "y": 0, "delivered": False},
        ]})
    assert reg["ok"]
    post(client, f"/api/profile-sections/{pid}/confirm-endpoint", {"point_code": "P1"})

    before = get(client, "/api/endpoint-groups", {"project": project})["total"]
    resp = post(client, f"/api/profile-sections/{pid}/review", {})
    assert resp["ok"] is False
    assert resp["code"] == "same_group_confirmation_missing"
    assert "缺同组确认" in resp["message"]
    assert resp["details"]["missing_points"] == ["P2"]
    after = get(client, "/api/endpoint-groups", {"project": project})["total"]
    assert after == before  # 没有补造任何同组接件
    detail = get(client, f"/api/profile-sections/{pid}")["profile"]
    assert detail["snapshots"] == []
    assert profile_row(client, pid)["status"] != "已审核"


# ---------------------------------------------------------------------------
# 5. 新组只生效 P2 + 旧 P1 混版 -> 缺同组 P1，不能批准成 29 米
# ---------------------------------------------------------------------------

def test_mixed_old_p1_new_p2_rejected_missing_same_group_p1(client):
    t = tag()
    project = f"混版项目-{t}"
    old_m, new_m, prof = f"EG-OLDM-{t}", f"EG-NEWM-{t}", f"PROF-MIX-{t}"
    created = post(client, "/api/profile-sections", {
        "profile_no": prof, "project": project,
        "endpoint_codes": ["P1", "P2"], "drawing_distance_m": 29})
    pid = created["profile"]["profile_id"]
    assert post(client, "/api/endpoint-groups", {
        "group_no": old_m, "project": project, "kind": "original_intake",
        "version_label": "25米旧组", "profile_id": pid,
        "endpoints": [{"point_code": "P1", "x": 0, "y": 0},
                       {"point_code": "P2", "x": 25, "y": 0}]} )["ok"]
    # 新组只生效 P2：新 P1=(1,0) 登记但未交付
    assert post(client, "/api/endpoint-groups", {
        "group_no": new_m, "project": project, "kind": "revision",
        "version_label": "28米新组·仅P2生效", "based_on_group_no": old_m,
        "endpoints": [{"point_code": "P1", "x": 1, "y": 0, "delivered": False},
                       {"point_code": "P2", "x": 29, "y": 0, "delivered": True}]})["ok"]

    resp = post(client, f"/api/profile-sections/{pid}/review", {"endpoint_refs": [
        {"point_code": "P1", "group_no": old_m},   # 旧 P1 = (0,0)
        {"point_code": "P2", "group_no": new_m},   # 新 P2 = (29,0)
    ]})
    assert resp["ok"] is False
    assert resp["code"] == "mixed_version_missing_same_group"
    assert resp["details"]["missing_points"][0] == "P1"
    assert "P1" in resp["message"] and "同组" in resp["message"]
    assert resp["details"]["would_be_distance_m"] == pytest.approx(29.0)

    # 绝不能批准成 29 米：无快照、状态未审核、没有保存 29 米
    detail = get(client, f"/api/profile-sections/{pid}")["profile"]
    assert detail["snapshots"] == []
    row = profile_row(client, pid)
    assert row["status"] != "已审核"
    assert row.get("实际采用距离") is None
    # 两组记录都还在，坐标未被改写
    assert get(client, f"/api/endpoint-groups/{old_m}")["group"]["distance_m"] == 25.0
    assert get(client, f"/api/endpoint-groups/{new_m}")["group"]["endpoints"][1]["x"] == 29.0


# ---------------------------------------------------------------------------
# 6. 原批次补齐 P3：响应丢失后幂等重试，不重复写入；P3 可用于后来的剖面
# ---------------------------------------------------------------------------

def test_p3_supplement_idempotent_retry_and_later_p3_profile(client):
    w = canon_world(client, tag())
    batch_no, project = w["batch_no"], w["project"]
    p3_no = w["p3_receipt"]["receipt_no"]
    p1_before = get(client, "/api/survey-receipts", {"batch_no": batch_no, "point_code": "P1"})["items"][0]
    p2_before = get(client, "/api/survey-receipts", {"batch_no": batch_no, "point_code": "P2"})["items"][0]

    supplement = {"point_code": "P3", "坐标X": 12, "坐标Y": 7}
    # 第一次补测保存（模拟补测已保存但响应丢失 -> 客户端用同一幂等键重试）
    first = post(client, f"/api/survey-batches/{batch_no}/resubmit",
                 {**supplement, "idempotency_key": f"p3-fix-{w['tag']}"})
    assert first["ok"] is True and first["code"] == "supplement_accepted"
    assert first["receipt"]["receipt_no"] == p3_no  # 沿用原批次回执号
    assert first["receipt"]["status"] == "accepted"
    assert (first["receipt"]["x"], first["receipt"]["y"]) == (12.0, 7.0)

    # 重试：同一幂等键 -> 回放，不重复写入
    retry = post(client, f"/api/survey-batches/{batch_no}/resubmit",
                 {**supplement, "idempotency_key": f"p3-fix-{w['tag']}"})
    assert retry["ok"] is True
    assert retry["code"] == "resubmit_idempotent_replay"
    assert retry["idempotent_replay"] is True
    assert retry["receipt"]["receipt_no"] == p3_no

    # “刷新测绘列表”后再无键重试一次
    listing = get(client, "/api/survey-batches", {"project": project})
    assert listing["total"] == 1
    batch_view = listing["items"][0]
    assert len(batch_view["receipts"]) == 3
    p3_view = next(r for r in batch_view["receipts"] if r["point_code"] == "P3")
    assert p3_view["status"] == "accepted" and p3_view["usable"] is True

    plain_retry = post(client, f"/api/survey-batches/{batch_no}/resubmit", supplement)
    assert plain_retry["ok"] is True and plain_retry["receipt"]["receipt_no"] == p3_no

    # 批次与回执数量不增长；P1/P2 已核定回执原样
    receipts = get(client, "/api/survey-receipts", {"batch_no": batch_no})["items"]
    assert len(receipts) == 3
    p1_after = next(r for r in receipts if r["point_code"] == "P1")
    p2_after = next(r for r in receipts if r["point_code"] == "P2")
    assert p1_after["receipt_no"] == p1_before["receipt_no"]
    assert p1_after["updated_at"] == p1_before["updated_at"]
    assert len(p1_after["history"]) == len(p1_before["history"]) == 1
    assert p2_after["receipt_no"] == p2_before["receipt_no"]
    assert p2_after["updated_at"] == p2_before["updated_at"]

    # 通用测点列表每个编号仅一行（镜像 upsert 不产生重复）
    pts = get(client, "/api/survey_point", {"所属项目": project, "size": 200})["items"]
    for code in ("P1", "P2", "P3"):
        assert len([r for r in pts if r["测点编号"] == code]) == 1

    # 已核定的 P1/P2 新组不被重复写入
    groups = get(client, "/api/endpoint-groups", {"project": project})["items"]
    assert {g["group_no"] for g in groups} == {w["old_no"], w["new_no"]}

    # ---- 后来一个以 P3 为端点的剖面：复用原批次放行的 P3 回执 --------------
    p3_group = f"EG-P3L-{w['tag']}"
    reg = post(client, "/api/endpoint-groups", {
        "group_no": p3_group, "project": project, "kind": "manual",
        "version_label": "P3补测后新剖面组", "source_batch_no": batch_no,
        "endpoints": [
            {"point_code": "P3", "x": 12, "y": 7, "receipt_no": p3_no},
            {"point_code": "P1", "x": 1, "y": 0, "receipt_no": w["p1_receipt"]["receipt_no"]},
        ]})
    assert reg["ok"]
    post(client, f"/api/endpoint-groups/{p3_group}/verify", {})
    later_prof = post(client, "/api/profile-sections", {
        "profile_no": f"PROF-P3-LATER-{w['tag']}", "project": project,
        "endpoint_codes": ["P3", "P1"], "group_no": p3_group,
    })
    later_pid = later_prof["profile"]["profile_id"]
    submitted = post(client, f"/api/profile-sections/{later_pid}/submit", {"group_no": p3_group})
    assert submitted["ok"]
    approved_later = post(client, f"/api/profile-sections/{later_pid}/review",
                          {"group_no": p3_group, "reviewer": "审图员丙"})
    assert approved_later["ok"] is True, approved_later
    rv = approved_later["review"]
    expected_dist = math.hypot(12 - 1, 7 - 0)
    assert rv["distance_m"] == pytest.approx(expected_dist)
    rv_coords = {c["point_code"]: (c["x"], c["y"]) for c in rv["coords"]}
    assert rv_coords["P3"] == (12.0, 7.0)

    # ---- 回到已批准的原图核对当时坐标：仍为 25 米旧坐标快照 --------------
    # 先按旧组批准原图（本世界此前未审核原图）
    orig_approved = post(client, f"/api/profile-sections/{w['pid']}/review", {"reviewer": "审图员甲"})
    assert orig_approved["ok"] is True
    orig_detail = get(client, f"/api/profile-sections/{w['pid']}")["profile"]
    assert len(orig_detail["snapshots"]) == 1
    snap = orig_detail["snapshots"][0]
    assert snap["distance_m"] == pytest.approx(25.0)
    snap_coords = {c["point_code"]: (c["x"], c["y"]) for c in snap["coords"]}
    assert snap_coords["P1"] == (0.0, 0.0)
    assert snap_coords["P2"] == (25.0, 0.0)
    orig_row = profile_row(client, w["pid"])
    assert orig_row["status"] == "已审核"
    assert orig_row["审核快照"]["distance_m"] == pytest.approx(25.0)


# ---------------------------------------------------------------------------
# 7. 兼容既有通用接口：批量登记分派 & 通用动作携带 params 走同一审核引擎
# ---------------------------------------------------------------------------

def test_generic_survey_point_create_dispatches_batch(client):
    t = tag()
    resp = post(client, "/api/survey_point", {
        "values": {
            "project": f"泛型批次项目-{t}",
            "points": [
                {"point_code": "Q1", "坐标X": 0, "坐标Y": 0},
                {"point_code": "Q2", "坐标X": 3, "坐标Y": 4},
            ],
        }})
    assert resp["ok"] is True, resp
    entry = resp["entry"]
    assert entry["code"] == "batch_submitted"
    assert len(entry["receipts"]) == 2
    assert {r["point_code"] for r in entry["receipts"]} == {"Q1", "Q2"}


def test_generic_profile_action_review_with_params(client):
    w = canon_world(client, tag())
    r = client.post(f"/api/profile_section/{w['pid']}/actions",
                    json={"action": "审核通过", "params": {"group_no": w["old_no"], "reviewer": "通用动作审核员"}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True, body
    assert body["entry"]["status"] == "已审核"
    assert body["entry"]["实际采用距离"] == pytest.approx(25.0)
    assert body["entry"]["审核人"] == "通用动作审核员"


def test_generic_action_on_unlinked_seed_profile_keeps_legacy_flow(client):
    """未纳入工作流的既有剖面动作仍走基类状态流转，不被新规则误伤。"""
    # seed profile id=1（PROF-0001，待编绘）：先开始编绘
    r = client.post("/api/profile_section/1/actions", json={"action": "开始编绘"})
    body = r.json()
    assert body["ok"] is True, body
    assert body["entry"]["status"] == "编绘中"


def test_generic_profile_detail_carries_linked_group_before_review(client):
    """通用剖面详情 GET /api/profile_section/{id} 在审定前也能看到实际受理端点组。"""
    w = canon_world(client, tag())
    row = profile_row(client, w["pid"])
    assert row["关联端点组"] == w["old_no"]
    # 通用列表接口同样返回该剖面行
    listing = get(client, "/api/profile_section", {"size": 200})
    target = next(r for r in listing["items"] if r["id"] == w["pid"])
    assert target["关联端点组"] == w["old_no"]


def test_chinese_key_aliases_and_generic_batch_dispatch(client):
    """中文键与别名载荷也能驱动批次与审核。"""
    t = tag()
    resp = post(client, "/api/survey_point", {
        "values": {
            "所属项目": f"中文别名项目-{t}",
            "测点列表": [
                {"测点编号": "C1", "坐标X": "0", "坐标Y": "0"},
                {"测点编号": "C2", "坐标X": "4", "坐标Y": "3"},
            ],
        }})
    assert resp["ok"] is True, resp
    assert resp["entry"]["code"] == "batch_submitted"
    assert {r["point_code"] for r in resp["entry"]["receipts"]} == {"C1", "C2"}

    project = f"中文审核项目-{t}"
    prof = post(client, "/api/profile-sections", {
        "剖面编号": f"PROF-CN-{t}", "所属项目": project,
        "endpoint_codes": ["P1", "P2"], "图上距离": 25,
    })
    pid = prof["profile"]["profile_id"]
    grp = post(client, "/api/endpoint-groups", {
        "接件编号": f"JG-CN-{t}", "所属项目": project, "类型": "original_intake",
        "版本": "25米旧组", "profile_id": pid,
        "端点": [{"point_code": "P1", "x": 0, "y": 0}, {"point_code": "P2", "x": 25, "y": 0}],
    })
    assert grp["ok"] and grp["group"]["group_no"] == f"JG-CN-{t}"
    # 审核使用中文组键别名 + 中文动作
    review = post(client, f"/api/profile-sections/{pid}/review",
                  {"action": "审核通过", "端点组": f"JG-CN-{t}", "审核人": "中文审核员"})
    assert review["ok"] is True, review
    assert review["review"]["distance_m"] == 25.0
    assert profile_row(client, pid)["审核人"] == "中文审核员"
