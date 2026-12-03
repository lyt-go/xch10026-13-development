"""成组复测领域工作流：批次逐点回执、受理端点组、剖面版本资格与审核快照。

业务不变量（对应任务叙事）：
1. 批量提交 P1/P2/P3 后逐点出具回执；坐标缺项的测点只标记自身为“待补测”，
   不影响同批次其他测点与使用它们的剖面。
2. 一个端点组的两端必须属于同一套坐标；审核通过时两端必须是同一套已核对坐标。
3. 已为原剖面登记接件的旧端点组（25 米）对该原图仍然有效（ grandfathered ），
   但新建剖面引用旧组一律拒绝，且不会为新剖面开具旧坐标回执。
4. 剖面侧只收到部分端点确认时，服务端用测绘端已正式交付的原接件组找回完整组；
   源端第二点确实未交付时，明确报“缺同组确认”，绝不补造接件。
5. 改用新整套坐标必须先修正图上距离并重新核对；图面距离与组距离不一致时审核失败，
   不得保存混版距离（如旧 P1=0 与新 P2=29 混算的 29 米）。
6. 审核通过后追加不可变快照，旧图事后仍可查到实际采用的坐标与距离。
7. 原批次内补测同一测点按 (批次, 测点) 原地更新回执，幂等重试不重复写入
   批次、回执与已核定的 P1/P2。

持久化：全部工作流实体保存在 store 的 ``survey_workflow`` 模块单条状态行文档中，
并把读模型镜像到通用的 ``survey_point`` / ``profile_section`` / ``project_register``
模块，使既有列表与详情接口也能看到批次、回执与端点组关联。
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from app.store import store


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

TOL = 1e-6


def now_ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def norm_code(value: Any) -> str:
    """测点编号归一化：去空白、大写（p1 -> P1）。"""
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    return text.upper()


def parse_number(value: Any) -> float | None:
    """宽容解析坐标/距离；空值与无法解析的值返回 None。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text or text in {"—", "-", "/", "null", "None"}:
        return None
    # 去掉常见单位与千分位
    cleaned = text.replace(",", "").replace("米", "").replace("m", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return None


def coord_distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def fmt_distance(value: float) -> str:
    """距离展示：整数去 .0，其余保留两位。"""
    if abs(value - round(value)) < TOL:
        return str(int(round(value)))
    return f"{value:.2f}".rstrip("0").rstrip(".")


class WorkflowError(Exception):
    """业务规则失败；router 统一转成 {ok:false, code, message, ...details}。"""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _pick(payload: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in payload and payload[key] not in (None, ""):
            return payload[key]
    return default


# 通用模块字段（与 app/services 中 LIST_FIELDS 保持一致，避免循环导入）
POINT_FIELDS = ["测点编号", "所属项目", "坐标X", "坐标Y", "高程", "测点类型", "布设人", "备注说明"]
PROFILE_FIELDS = ["剖面编号", "所属项目", "剖面起点", "剖面终点", "水平比例尺", "垂直比例尺", "编绘人", "备注说明"]
PROJECT_FIELDS = ["项目编号", "项目名称", "工程地点", "勘察阶段", "建设单位", "项目负责人", "登记日期", "备注说明"]


def empty_doc() -> dict[str, Any]:
    return {
        "batches": [],
        "receipts": [],
        "groups": [],
        "profiles": {},
        "idempotency": {},
        "counters": {"batch": 0, "receipt": 0, "group": 0, "review": 0},
    }


# ---------------------------------------------------------------------------
# 工作流引擎
# ---------------------------------------------------------------------------


class SurveyGroupWorkflow:
    MODULE = "survey_workflow"

    # ---- 文档与行解析 -----------------------------------------------------

    def _doc(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        state_row = records[0] if records else None
        if state_row is None:
            # 自愈：理论上 seed / upsert 已保证存在
            records.append({"id": 1, "status": "就绪", "pending": False,
                            "abnormal": False, "name": "成组复测工作流状态", "doc": empty_doc()})
            state_row = records[0]
        doc = state_row.get("doc")
        if not isinstance(doc, dict):
            doc = empty_doc()
            state_row["doc"] = doc
        for key, default in empty_doc().items():
            doc.setdefault(key, default if not isinstance(default, (dict, list)) else ({} if key == "profiles" or key == "idempotency" else []))
        doc.setdefault("counters", {"batch": 0, "receipt": 0, "group": 0, "review": 0})
        return doc

    def _state(self, doc: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
        key = str(int(row["id"]))
        state = doc["profiles"].get(key)
        if not isinstance(state, dict):
            start = row.get("剖面起点")
            end = row.get("剖面终点")
            codes = [c for c in (norm_code(start), norm_code(end)) if c]
            drawing = parse_number(row.get("图上距离") or row.get("距离") or row.get("剖面距离"))
            state = {
                "profile_id": int(row["id"]),
                "profile_no": row.get("剖面编号", ""),
                "project": row.get("所属项目", ""),
                "endpoint_codes": codes or ["P1", "P2"],
                "drawing_distance_m": drawing,
                "drawing_updated_at": None,
                "linked_group_no": row.get("关联端点组") or row.get("实际采用端点组"),
                "link_history": [],
                "adoption": None,
                "confirmations": {},
                "recheck": None,
                "submissions": [],
                "review": None,
                "snapshots": [],
                "last_error": None,
                "created_at": now_ts(),
                "updated_at": now_ts(),
            }
            doc["profiles"][key] = state
        return state

    def resolve_profile_row(self, ref: Any) -> dict[str, Any] | None:
        if ref is None:
            return None
        text = str(ref).strip()
        if text.isdigit():
            row = store.find("profile_section", int(text))
            if row:
                return row
        rows = store.rows("profile_section")
        return next(
            (r for r in rows if str(r.get("剖面编号", "")).strip() == text or str(r.get("id")) == text),
            None,
        )

    def resolve_project(self, project: str) -> None:
        """确保项目存在且已立项（工作流不被样例项目状态卡住）。"""
        project = (project or "").strip()
        if not project:
            return
        rows = store.rows("project_register")
        if any(r.get("项目名称") == project for r in rows):
            return
        with store.edit("project_register") as pres:
            existing = next((r for r in pres if r.get("项目名称") == project), None)
            if existing:
                return
            new_id = max((int(r.get("id", 0)) for r in pres), default=0) + 1
            entry = {"id": new_id, "status": "已立项", "pending": False, "abnormal": False}
            entry.update({
                "项目编号": f"PROJ-WF-{new_id:04d}",
                "项目名称": project,
                "工程地点": project,
                "勘察阶段": "测绘复测",
                "建设单位": "成组复测项目",
                "项目负责人": "测绘员",
                "登记日期": datetime.now().strftime("%Y-%m-%d"),
                "备注说明": "成组复测工作流自动建档",
            })
            pres.append(entry)

    # ---- 镜像写回通用模块 -------------------------------------------------

    def _upsert_point_mirror(
        self, *, project: str, code: str, payload: dict[str, Any],
        receipt: dict[str, Any], group_no: str | None,
    ) -> dict[str, Any]:
        x = receipt.get("x")
        y = receipt.get("y")
        z = parse_number(_pick(payload, "高程", "坐标Z", "z"))
        with store.edit("survey_point") as rows:
            row = next(
                (r for r in rows if norm_code(r.get("测点编号")) == code and r.get("所属项目") == project),
                None,
            )
            if row is None:
                row = {"id": max((int(r.get("id", 0)) for r in rows), default=0) + 1}
                row.update({field: "" for field in POINT_FIELDS})
                rows.append(row)
            row.update({
                "测点编号": code,
                "所属项目": project,
                "坐标X": x if x is not None else _pick(payload, "坐标X", "x", "X", default=""),
                "坐标Y": y if y is not None else _pick(payload, "坐标Y", "y", "Y", default=""),
                "高程": z if z is not None else "",
                "测点类型": _pick(payload, "测点类型", default="成组复测端点"),
                "布设人": _pick(payload, "布设人", "测绘员", default="测绘员"),
                "备注说明": f"批次 {receipt['batch_no']} 回执 {receipt['receipt_no']}：{receipt['status_label']}",
                # 工作流读模型字段
                "批次编号": receipt["batch_no"],
                "回执号": receipt["receipt_no"],
                "回执状态": receipt["status_label"],
                "回执结论": receipt["message"],
                "正式交付": "是" if receipt.get("delivered") else "否",
                "可供剖面采用": "是" if receipt.get("usable") else "否",
                "可取用时间": receipt.get("available_at") or "",
                "端点组编号": group_no or receipt.get("group_no") or "",
                "坐标版本": receipt.get("version_label", ""),
                "缺项字段": "、".join(receipt.get("missing_fields", [])),
                "复测次数": receipt.get("attempt", 1),
                "status": "已复测" if receipt["status"] == "accepted" else "待补测",
                "pending": receipt["status"] != "accepted",
                "abnormal": False,
            })
            return dict(row)

    def _stamp_profile_row(self, profile_id: int, stamps: dict[str, Any]) -> dict[str, Any] | None:
        with store.edit("profile_section") as rows:
            row = next((r for r in rows if int(r.get("id", 0)) == int(profile_id)), None)
            if row is None:
                return None
            row.update(stamps)
            return dict(row)

    def _create_profile_row(
        self, *, profile_no: str, project: str, codes: list[str],
        drawing_distance: float | None, editor: str, extra: dict[str, Any],
        status: str = "已提交",
    ) -> dict[str, Any]:
        with store.edit("profile_section") as rows:
            row = {
                "id": max((int(r.get("id", 0)) for r in rows), default=0) + 1,
                "status": status,
                "pending": status not in ("已审核",),
                "abnormal": False,
            }
            row.update({field: "" for field in PROFILE_FIELDS})
            row.update({
                "剖面编号": profile_no,
                "所属项目": project,
                "剖面起点": codes[0] if codes else "P1",
                "剖面终点": codes[-1] if len(codes) > 1 else (codes[0] if codes else "P2"),
                "编绘人": editor or "剖面编辑",
                "备注说明": extra.get("note", "成组复测工作流剖面"),
            })
            if drawing_distance is not None:
                row["图上距离"] = drawing_distance
            for key, value in extra.items():
                if key not in row:
                    row[key] = value
            rows.append(row)
            return dict(row)

    # ---- 批次提交 ---------------------------------------------------------

    def batch_submit(self, payload: dict[str, Any], idempotency_key: str | None = None) -> dict[str, Any]:
        # 兼容 {batch: {project, batch_no, ...}, points: [...]} 等嵌套包装
        nested_batch = payload.get("batch") if isinstance(payload.get("batch"), dict) else {}
        merged: dict[str, Any] = {**nested_batch, **payload}
        project = str(_pick(merged, "project", "所属项目", "项目名称", default="") or "").strip()
        if not project:
            raise WorkflowError("project_required", "批量提交必须指定所属项目（project / 所属项目）")
        self.resolve_project(project)

        raw_points = (
            merged.get("points") or merged.get("items") or merged.get("测点")
            or merged.get("测点列表") or merged.get("point_list")
            or merged.get("measurements") or merged.get("records") or []
        )
        if isinstance(raw_points, dict):
            raw_points = [raw_points]
        if not isinstance(raw_points, list) or not raw_points:
            raise WorkflowError("points_required", "批量提交必须包含 points 测点列表（P1、P2、P3…）")

        client_key = idempotency_key or merged.get("idempotency_key") or merged.get("幂等键")
        batch_no = str(_pick(merged, "batch_no", "批次编号", "batch_id", "批次号", default="") or "").strip()
        submitter = str(_pick(merged, "submitter", "布设人", "测绘员", default="测绘员") or "测绘员")
        note = str(_pick(merged, "note", "备注", "备注说明", default="成组复测批量提交") or "")
        mirror_jobs: list[tuple[dict[str, Any], dict[str, Any], str | None]] = []

        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            if client_key and client_key in doc["idempotency"]:
                saved = doc["idempotency"][client_key]
                batch = self._batch_view(doc, saved["batch_no"])
                return {
                    "ok": True, "code": "batch_idempotent_replay",
                    "message": "该批量提交已受理，按幂等键返回原批次回执，未重复写入。",
                    "idempotent_replay": True, "batch": batch,
                    "receipts": [self._receipt_view(r) for r in doc["receipts"] if r["batch_no"] == saved["batch_no"]],
                }

            if not batch_no:
                doc["counters"]["batch"] += 1
                batch_no = f"PC-{datetime.now().strftime('%Y%m%d')}-{doc['counters']['batch']:03d}"
            existing_batch = next((b for b in doc["batches"] if b["batch_no"] == batch_no), None)
            if existing_batch is not None:
                # 同批次号重复提交：返回既有批次（重试安全）
                return {
                    "ok": True, "code": "batch_exists",
                    "message": f"批次 {batch_no} 已存在，返回原批次与逐点回执。",
                    "idempotent_replay": True,
                    "batch": self._batch_view(doc, batch_no),
                    "receipts": [self._receipt_view(r) for r in doc["receipts"] if r["batch_no"] == batch_no],
                }

            batch = {
                "batch_no": batch_no,
                "project": project,
                "submitter": submitter,
                "kind": "grouped_resurvey",
                "note": note,
                "created_at": now_ts(),
                "point_count": len(raw_points),
                "accepted_count": 0,
                "supplement_count": 0,
            }
            doc["batches"].append(batch)

            point_results: list[dict[str, Any]] = []
            for item in raw_points:
                if not isinstance(item, dict):
                    point_results.append({"ok": False, "point_code": None,
                                          "code": "bad_point", "message": "测点条目必须是对象"})
                    continue
                code = norm_code(_pick(item, "point_code", "code", "point", "测点编号", "点号"))
                if not code:
                    point_results.append({"ok": False, "point_code": None,
                                          "code": "point_code_missing", "message": "存在缺少测点编号的条目"})
                    continue
                x = parse_number(_pick(item, "坐标X", "x", "X", "coord_x"))
                y = parse_number(_pick(item, "坐标Y", "y", "Y", "coord_y"))
                missing: list[str] = []
                if x is None:
                    missing.append("坐标X")
                if y is None:
                    missing.append("坐标Y")

                doc["counters"]["receipt"] += 1
                receipt_no = f"RC-{doc['counters']['receipt']:04d}"
                ts = now_ts()
                if not missing:
                    receipt = {
                        "receipt_no": receipt_no, "batch_no": batch_no, "project": project,
                        "point_code": code, "point_ref": str(_pick(item, "测点编号", default=code)),
                        "x": x, "y": y,
                        "z": parse_number(_pick(item, "高程", "坐标Z", "z")),
                        "coordinate_system": str(_pick(item, "坐标系", "coordinate_system", default="同一坐标系")),
                        "missing_fields": [], "status": "accepted",
                        "status_label": "验收通过·可供剖面采用",
                        "message": f"{code} 坐标验收通过（X={fmt_distance(x)}, Y={fmt_distance(y)}），回执 {receipt_no} 自 {ts} 起可供剖面采用。",
                        "delivered": True, "delivered_at": ts,
                        "usable": True, "available_at": ts,
                        "group_no": None, "version_label": str(_pick(item, "version_label", "坐标版本", default="")),
                        "attempt": 1, "idempotency_key": client_key,
                        "created_at": ts, "updated_at": ts,
                        "history": [{"at": ts, "action": "batch_submit", "status": "accepted",
                                     "note": "批量提交并验收通过，测绘端正式交付"}],
                    }
                    batch["accepted_count"] += 1
                else:
                    receipt = {
                        "receipt_no": receipt_no, "batch_no": batch_no, "project": project,
                        "point_code": code, "point_ref": str(_pick(item, "测点编号", default=code)),
                        "x": x, "y": y,
                        "z": parse_number(_pick(item, "高程", "坐标Z", "z")),
                        "coordinate_system": str(_pick(item, "坐标系", "coordinate_system", default="同一坐标系")),
                        "missing_fields": missing, "status": "needs_supplement",
                        "status_label": "缺项待补测",
                        "message": f"{code} 缺少{'、'.join(missing)}，本点不予验收、留待补测；不影响同批次其他测点。",
                        "delivered": False, "delivered_at": None,
                        "usable": False, "available_at": None,
                        "group_no": None, "version_label": "",
                        "attempt": 1, "idempotency_key": client_key,
                        "created_at": ts, "updated_at": ts,
                        "history": [{"at": ts, "action": "batch_submit", "status": "needs_supplement",
                                     "note": f"缺项：{'、'.join(missing)}，逐点回执标明待补测"}],
                    }
                    batch["supplement_count"] += 1
                doc["receipts"].append(receipt)
                point_results.append({
                    "ok": receipt["status"] == "accepted",
                    "point_code": code,
                    "receipt_no": receipt_no,
                    "status": receipt["status"],
                    "status_label": receipt["status_label"],
                    "missing_fields": missing,
                    "usable": receipt["usable"],
                    "available_at": receipt["available_at"],
                    "x": x, "y": y,
                    "message": receipt["message"],
                })
                # 镜像到测绘布点列表（事务提交后写，避免跨模块嵌套事务）
                mirror_jobs.append((item, receipt, None))

            if client_key:
                doc["idempotency"][client_key] = {"kind": "batch_submit", "batch_no": batch_no, "at": now_ts()}

            receipts = [self._receipt_view(r) for r in doc["receipts"] if r["batch_no"] == batch_no]
            result = {
                "ok": True,
                "code": "batch_submitted",
                "message": (f"批次 {batch_no} 已受理，共 {len(point_results)} 个测点："
                            f"{batch['accepted_count']} 点验收通过可取用，{batch['supplement_count']} 点缺项待补测。"),
                "idempotent_replay": False,
                "batch": self._batch_view(doc, batch_no),
                "receipts": receipts,
                "point_results": point_results,
            }

        # 事务提交后再写通用模块镜像（各自独立事务，避免跨模块嵌套锁）
        for item, receipt, group_no in mirror_jobs:
            self._upsert_point_mirror(project=project, code=receipt["point_code"], payload=item,
                                       receipt=receipt, group_no=group_no)
        return result

    # ---- 原批次补测（幂等） ----------------------------------------------

    def resubmit_point(self, batch_no: str, point_code: str, payload: dict[str, Any],
                       idempotency_key: str | None = None) -> dict[str, Any]:
        code = norm_code(point_code or _pick(payload, "point_code", "code", "测点编号"))
        key = idempotency_key or payload.get("idempotency_key") or payload.get("幂等键")
        if not batch_no or not code:
            raise WorkflowError("bad_request", "必须指定批次号与测点编号")

        mirror_jobs: list[tuple[dict[str, Any], dict[str, Any], str | None]] = []
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            batch = next((b for b in doc["batches"] if b["batch_no"] == batch_no), None)
            if batch is None:
                raise WorkflowError("batch_not_found", f"原批次 {batch_no} 不存在，不能在批次外补测")
            receipt = next(
                (r for r in doc["receipts"] if r["batch_no"] == batch_no and norm_code(r["point_code"]) == code),
                None,
            )
            if receipt is None:
                raise WorkflowError("receipt_not_found",
                                    f"批次 {batch_no} 中没有测点 {code} 的原回执；补测只能在原批次重提已登记测点")

            if key and key in doc["idempotency"]:
                saved = doc["idempotency"][key]
                old = next((r for r in doc["receipts"] if r["receipt_no"] == saved.get("receipt_no")), receipt)
                return {
                    "ok": True, "code": "resubmit_idempotent_replay",
                    "message": f"补测请求已保存过（幂等键 {key}），返回原回执 {old['receipt_no']}，未重复写入。",
                    "idempotent_replay": True,
                    "batch_no": batch_no,
                    "receipt": self._receipt_view(old),
                    "batch": self._batch_view(doc, batch_no),
                }

            x = parse_number(_pick(payload, "坐标X", "x", "X", "coord_x", default=receipt.get("x")))
            y = parse_number(_pick(payload, "坐标Y", "y", "Y", "coord_y", default=receipt.get("y")))
            missing = [name for name, val in (("坐标X", x), ("坐标Y", y)) if val is None]
            ts = now_ts()
            receipt["attempt"] = int(receipt.get("attempt", 1)) + 1
            receipt["updated_at"] = ts
            receipt["history"].append({
                "at": ts, "action": "supplement_resubmit", "attempt": receipt["attempt"],
                "status": "accepted" if not missing else "needs_supplement",
                "note": "原批次只重提本点补测" + ("；坐标仍缺：" + "、".join(missing) if missing else "；坐标补齐并验收通过"),
                "idempotency_key": key,
            })
            if missing:
                receipt["missing_fields"] = missing
                receipt["status"] = "needs_supplement"
                receipt["status_label"] = "缺项待补测"
                receipt["usable"] = False
                receipt["message"] = f"{code} 补测后仍缺少{'、'.join(missing)}，继续留待补测。"
                result_code = "still_missing"
            else:
                receipt["x"], receipt["y"] = x, y
                receipt["z"] = parse_number(_pick(payload, "高程", "坐标Z", "z", default=receipt.get("z")))
                receipt["missing_fields"] = []
                receipt["status"] = "accepted"
                receipt["status_label"] = "补测验收通过·可供剖面采用"
                receipt["delivered"] = True
                receipt["delivered_at"] = receipt.get("delivered_at") or ts
                receipt["usable"] = True
                receipt["available_at"] = ts
                receipt["message"] = (f"{code} 补测坐标已保存并验收通过（X={fmt_distance(x)}, Y={fmt_distance(y)}），"
                                      f"沿用原批次回执 {receipt['receipt_no']}，自 {ts} 起可供剖面采用。")
                result_code = "supplement_accepted"
                if key:
                    doc["idempotency"][key] = {"kind": "point_resubmit", "batch_no": batch_no,
                                               "point_code": code, "receipt_no": receipt["receipt_no"], "at": ts}

            result = {
                "ok": not missing,
                "code": result_code,
                "message": receipt["message"],
                "idempotent_replay": False,
                "batch_no": batch_no,
                "receipt": self._receipt_view(receipt),
                "batch": self._batch_view(doc, batch_no),
            }
            mirror_jobs.append((payload, receipt, receipt.get("group_no")))

        for item, rcpt, group_no in mirror_jobs:
            self._upsert_point_mirror(project=rcpt["project"], code=code, payload=item,
                                      receipt=rcpt, group_no=group_no)
        return result

    # ---- 查询：批次与回执 -------------------------------------------------

    def list_batches(self, project: str | None = None, point_code: str | None = None,
                     status: str | None = None) -> dict[str, Any]:
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            batches = []
            for batch in doc["batches"]:
                if project and batch["project"] != project:
                    continue
                receipts = [r for r in doc["receipts"] if r["batch_no"] == batch["batch_no"]]
                if point_code and not any(norm_code(r["point_code"]) == norm_code(point_code) for r in receipts):
                    continue
                if status:
                    if status in ("accepted", "已通过", "可取用") and not any(r["status"] == "accepted" for r in receipts):
                        continue
                    if status in ("needs_supplement", "待补测", "缺项") and not any(r["status"] == "needs_supplement" for r in receipts):
                        continue
                batches.append(self._batch_view(doc, batch["batch_no"]))
            return {"ok": True, "items": batches, "total": len(batches)}

    def get_batch(self, batch_no: str) -> dict[str, Any]:
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            batch = next((b for b in doc["batches"] if b["batch_no"] == batch_no), None)
            if batch is None:
                raise WorkflowError("batch_not_found", f"批次 {batch_no} 不存在")
            return {"ok": True, "batch": self._batch_view(doc, batch_no),
                    "receipts": [self._receipt_view(r) for r in doc["receipts"] if r["batch_no"] == batch_no]}

    def list_receipts(self, batch_no: str | None = None, point_code: str | None = None,
                      project: str | None = None, status: str | None = None) -> dict[str, Any]:
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            items = []
            for r in doc["receipts"]:
                if batch_no and r["batch_no"] != batch_no:
                    continue
                if point_code and norm_code(r["point_code"]) != norm_code(point_code):
                    continue
                if project and r["project"] != project:
                    continue
                if status and r["status"] != status and r["status_label"] != status:
                    continue
                items.append(self._receipt_view(r))
            return {"ok": True, "items": items, "total": len(items)}

    def get_receipt(self, receipt_no: str) -> dict[str, Any]:
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            receipt = next((r for r in doc["receipts"] if r["receipt_no"] == receipt_no), None)
            if receipt is None:
                raise WorkflowError("receipt_not_found", f"回执 {receipt_no} 不存在")
            return {"ok": True, "receipt": self._receipt_view(receipt)}

    # ---- 端点组（接件） ---------------------------------------------------

    def register_group(self, payload: dict[str, Any]) -> dict[str, Any]:
        project = str(_pick(payload, "project", "所属项目", "项目名称", default="") or "").strip()
        if not project:
            raise WorkflowError("project_required", "登记端点组必须指定所属项目")
        self.resolve_project(project)

        endpoints_in = payload.get("endpoints") or payload.get("points") or payload.get("端点") or []
        if isinstance(endpoints_in, dict):
            endpoints_in = [endpoints_in]
        if not isinstance(endpoints_in, list) or not endpoints_in:
            raise WorkflowError("endpoints_required", "端点组必须包含 endpoints（两端测点及坐标）")

        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            group_no = str(_pick(payload, "group_no", "组编号", "接件编号", "intake_no", default="") or "").strip()
            if group_no and self._find_group(doc, group_no) is not None:
                return {"ok": True, "code": "group_exists", "idempotent_replay": True,
                        "message": f"端点组 {group_no} 已接件，原样返回。",
                        "group": self._group_view(self._find_group(doc, group_no))}
            if not group_no:
                doc["counters"]["group"] += 1
                group_no = f"EG-{doc['counters']['group']:04d}"

            endpoints: list[dict[str, Any]] = []
            for ep in endpoints_in:
                if not isinstance(ep, dict):
                    continue
                code = norm_code(_pick(ep, "point_code", "code", "point", "测点编号", "点号"))
                x = parse_number(_pick(ep, "x", "坐标X", "X"))
                y = parse_number(_pick(ep, "y", "坐标Y", "Y"))
                if not code or x is None or y is None:
                    raise WorkflowError(
                        "group_endpoint_incomplete",
                        f"端点组 {group_no} 的端点 {code or '?'} 坐标缺项，不能登记为完整接件",
                        {"endpoint": ep},
                    )
                delivered = bool(ep.get("delivered", True))
                endpoints.append({
                    "point_code": code,
                    "x": x, "y": y,
                    "receipt_no": ep.get("receipt_no") or _pick(ep, "回执号", default=None),
                    "delivered": delivered,
                    "delivered_at": now_ts() if delivered else None,
                    "confirmation_received": bool(ep.get("confirmation_received", False)),
                    "confirmed_at": ep.get("confirmed_at"),
                })

            distance = self._group_distance_from_endpoints(endpoints)
            kind = str(_pick(payload, "kind", "类型", default="manual") or "manual")
            registered_for_id = None
            registered_for_no = None
            profile_ref = _pick(payload, "profile_id", "profile_ref", "profile", "剖面编号", "profile_no")
            if profile_ref is not None:
                prow = self.resolve_profile_row(profile_ref)
                if prow is not None:
                    registered_for_id = int(prow["id"])
                    registered_for_no = prow.get("剖面编号", "")
            grandfathered = bool(payload.get("grandfathered", kind == "original_intake"))
            ts = now_ts()
            group = {
                "group_no": group_no,
                "kind": kind,
                "project": project,
                "coordinate_system": str(_pick(payload, "coordinate_system", "坐标系", default="同一坐标系")),
                "version_label": str(_pick(payload, "version_label", "版本", "坐标版本", default=f"{fmt_distance(distance)}米组")),
                "endpoints": endpoints,
                "distance_m": distance,
                "declared_distance_m": parse_number(_pick(payload, "distance_m", "distance", "距离", "图上距离")),
                "status": "verified" if payload.get("verify") or payload.get("status") == "verified" else "registered",
                "registered_at": ts,
                "verified_at": ts if (payload.get("verify") or payload.get("status") == "verified") else None,
                "source_batch_no": _pick(payload, "source_batch_no", "批次编号", "batch_no"),
                "based_on_group_no": _pick(payload, "based_on_group_no", "原接件组"),
                "registered_for_profile_id": registered_for_id,
                "registered_for_profile_no": registered_for_no,
                "grandfathered": grandfathered,
                "approvals": [],
                "note": str(_pick(payload, "note", "备注", default="") or ""),
                "created_at": ts,
                "updated_at": ts,
            }
            doc["groups"].append(group)

            # 关联到剖面工作流状态
            profile_detail = None
            if registered_for_id is not None:
                prow = store.find("profile_section", registered_for_id)
                state = self._state(doc, prow)
                state["linked_group_no"] = group_no
                state["endpoint_codes"] = [ep["point_code"] for ep in endpoints]
                if state.get("drawing_distance_m") is None or payload.get("set_drawing"):
                    state["drawing_distance_m"] = distance
                state["link_history"].append({"group_no": group_no, "at": ts, "reason": "register_group"})
                state["updated_at"] = ts
                profile_detail = self._profile_view(prow, state, doc)

            result = {"ok": True, "code": "group_registered",
                      "message": f"端点组 {group_no} 已接件：{len(endpoints)} 个端点同坐标系，距离 {fmt_distance(distance)} 米。",
                      "group": self._group_view(group), "profile": profile_detail}
            linked_profile_id = registered_for_id

        # 事务提交后把关联关系镜像到通用剖面行，使 GET /api/profile_section/{id} 也能看到实际受理组
        if linked_profile_id is not None:
            self._stamp_profile_row(int(linked_profile_id), {"关联端点组": group_no, "端点组编号": group_no})
        return result

    def list_groups(self, project: str | None = None) -> dict[str, Any]:
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            groups = [self._group_view(g) for g in doc["groups"] if not project or g["project"] == project]
            return {"ok": True, "items": groups, "total": len(groups)}

    def get_group(self, group_no: str) -> dict[str, Any]:
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            group = self._find_group(doc, group_no)
            if group is None:
                raise WorkflowError("group_not_found", f"端点组 {group_no} 不存在")
            return {"ok": True, "group": self._group_view(group)}

    def verify_group(self, group_no: str, by: str | None = None) -> dict[str, Any]:
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            group = self._find_group(doc, group_no)
            if group is None:
                raise WorkflowError("group_not_found", f"端点组 {group_no} 不存在")
            incomplete = [ep["point_code"] for ep in group["endpoints"]
                          if ep.get("x") is None or ep.get("y") is None]
            if incomplete:
                raise WorkflowError("group_incomplete",
                                    f"端点组 {group_no} 坐标缺项：{ '、'.join(incomplete) }，无法整套核对",
                                    {"missing_points": incomplete})
            distance = self._group_distance(group)
            group["distance_m"] = distance
            group["status"] = "verified"
            group["verified_at"] = now_ts()
            group["updated_at"] = group["verified_at"]
            return {"ok": True, "code": "group_verified",
                    "message": f"端点组 {group_no} 整套坐标已核对：两端同坐标系，距离 {fmt_distance(distance)} 米。",
                    "group": self._group_view(group)}

    def mark_group_delivered(self, group_no: str, codes: list[str] | None = None) -> dict[str, Any]:
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            group = self._find_group(doc, group_no)
            if group is None:
                raise WorkflowError("group_not_found", f"端点组 {group_no} 不存在")
            ts = now_ts()
            target = {norm_code(c) for c in (codes or [])}
            for ep in group["endpoints"]:
                if not target or norm_code(ep["point_code"]) in target:
                    ep["delivered"] = True
                    ep["delivered_at"] = ep.get("delivered_at") or ts
            group["updated_at"] = ts
            return {"ok": True, "code": "delivery_recorded",
                    "message": f"端点组 {group_no} 相关端点已记录测绘端正式交付。",
                    "group": self._group_view(group)}

    # ---- 改组核定（批次 P1/P2 成组） --------------------------------------

    def approve_batch_group(self, batch_no: str, payload: dict[str, Any]) -> dict[str, Any]:
        """同一次 P1、P2 改组核定：用批次中已验收的端点坐标生成新整套端点组。"""
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            batch = next((b for b in doc["batches"] if b["batch_no"] == batch_no), None)
            if batch is None:
                raise WorkflowError("batch_not_found", f"批次 {batch_no} 不存在")
            receipts = [r for r in doc["receipts"] if r["batch_no"] == batch_no and r["status"] == "accepted"]
            codes = [norm_code(c) for c in (payload.get("point_codes") or ["P1", "P2"])]
            chosen = []
            for code in codes:
                rc = next((r for r in receipts if norm_code(r["point_code"]) == code), None)
                if rc is None:
                    raise WorkflowError(
                        "group_revision_point_not_accepted",
                        f"改组核定要求 {code} 在批次 {batch_no} 中已验收交付；缺项测点不能组成新整套。",
                        {"missing_point": code},
                    )
                chosen.append(rc)
            group_no = str(_pick(payload, "group_no", "组编号", default="") or "").strip()
            if group_no and self._find_group(doc, group_no) is not None:
                return {"ok": True, "code": "group_exists", "idempotent_replay": True,
                        "message": f"改组端点组 {group_no} 已核定，原样返回。",
                        "group": self._group_view(self._find_group(doc, group_no))}
            if not group_no:
                doc["counters"]["group"] += 1
                group_no = f"EG-NEW-{doc['counters']['group']:03d}"
            ts = now_ts()
            endpoints = [{
                "point_code": rc["point_code"], "x": rc["x"], "y": rc["y"],
                "receipt_no": rc["receipt_no"], "delivered": True,
                "delivered_at": rc.get("delivered_at") or ts,
                "confirmation_received": False, "confirmed_at": None,
            } for rc in chosen]
            distance = self._group_distance_from_endpoints(endpoints)
            based_on = _pick(payload, "based_on_group_no", "原接件组")
            group = {
                "group_no": group_no,
                "kind": "revision",
                "project": batch["project"],
                "coordinate_system": chosen[0].get("coordinate_system", "同一坐标系"),
                "version_label": str(_pick(payload, "version_label", default=f"{fmt_distance(distance)}米新组")),
                "endpoints": endpoints,
                "distance_m": distance,
                "declared_distance_m": parse_number(_pick(payload, "distance_m")),
                "status": "registered",
                "registered_at": ts, "verified_at": None,
                "source_batch_no": batch_no,
                "based_on_group_no": based_on,
                "registered_for_profile_id": None,
                "registered_for_profile_no": None,
                "grandfathered": False,
                "approvals": [],
                "note": f"批次 {batch_no} 的 P1/P2 成组复测改组核定",
                "created_at": ts, "updated_at": ts,
            }
            doc["groups"].append(group)
            for rc in chosen:
                rc["group_no"] = group_no
                rc["version_label"] = group["version_label"]
            return {"ok": True, "code": "group_revision_approved",
                    "message": f"批次 {batch_no} 的 {'、'.join(codes)} 改组已核定为端点组 {group_no}，整套距离 {fmt_distance(distance)} 米；可执行整套核对。",
                    "group": self._group_view(group)}

    # ---- 剖面工作流 -------------------------------------------------------

    def create_profile(self, payload: dict[str, Any]) -> dict[str, Any]:
        project = str(_pick(payload, "project", "所属项目", "项目名称", default="") or "").strip()
        if not project:
            raise WorkflowError("project_required", "新建剖面必须指定所属项目")
        self.resolve_project(project)
        profile_no = str(_pick(payload, "profile_no", "剖面编号", "编号", default="") or "").strip()
        codes = [norm_code(c) for c in (payload.get("endpoint_codes") or payload.get("endpoints")
                                        or payload.get("points") or ["P1", "P2"])]
        codes = [c for c in codes if c]
        if not profile_no:
            profile_no = f"PROF-WF-{datetime.now().strftime('%H%M%S')}-{len(store.rows('profile_section')) + 1}"
        if next((r for r in store.rows("profile_section") if r.get("剖面编号") == profile_no), None):
            raise WorkflowError("profile_no_exists", f"剖面编号 {profile_no} 已存在")
        drawing = parse_number(_pick(payload, "drawing_distance_m", "图上距离", "distance_m", "距离"))
        editor = str(_pick(payload, "editor", "编绘人", default="剖面编辑") or "剖面编辑")
        extra = {"note": str(_pick(payload, "note", "备注", default="成组复测工作流剖面") or "")}
        row = self._create_profile_row(profile_no=profile_no, project=project, codes=codes,
                                      drawing_distance=drawing, editor=editor, extra=extra,
                                      status=str(_pick(payload, "status", default="已提交") or "已提交"))
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            state = self._state(doc, row)
            state["endpoint_codes"] = codes
            state["drawing_distance_m"] = drawing
            state["project"] = project
            linked_no = None
            group_no = _pick(payload, "group_no", "端点组编号", "关联端点组")
            if group_no:
                group = self._find_group(doc, str(group_no))
                if group is None:
                    raise WorkflowError("group_not_found", f"引用的端点组 {group_no} 不存在")
                self._check_legacy_ownership(state, group)
                state["linked_group_no"] = group["group_no"]
                linked_no = group["group_no"]
                state["link_history"].append({"group_no": group["group_no"], "at": now_ts(), "reason": "create_profile"})
                if state["drawing_distance_m"] is None:
                    state["drawing_distance_m"] = group["distance_m"]
            doc["profiles"][str(row["id"])] = state
            result = {"ok": True, "code": "profile_created",
                      "message": f"剖面 {profile_no} 已登记并关联端点组。",
                      "profile": self._profile_view(row, state, doc)}
        if linked_no:
            self._stamp_profile_row(int(row["id"]), {"关联端点组": linked_no, "端点组编号": linked_no})
        return result

    def profile_detail(self, ref: Any) -> dict[str, Any]:
        row = self.resolve_profile_row(ref)
        if row is None:
            raise WorkflowError("profile_not_found", f"剖面 {ref} 不存在")
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            state = self._state(doc, row)
            return {"ok": True, "profile": self._profile_view(row, state, doc)}

    def link_group(self, ref: Any, payload: dict[str, Any]) -> dict[str, Any]:
        row = self._require_profile(ref)
        group_no = str(_pick(payload, "group_no", "端点组编号", "组编号", default="") or "").strip()
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            state = self._state(doc, row)
            group = self._find_group(doc, group_no)
            if group is None:
                raise WorkflowError("group_not_found", f"端点组 {group_no} 不存在")
            self._check_legacy_ownership(state, group)
            state["linked_group_no"] = group["group_no"]
            if not state.get("endpoint_codes"):
                state["endpoint_codes"] = [ep["point_code"] for ep in group["endpoints"]]
            state["link_history"].append({"group_no": group["group_no"], "at": now_ts(),
                                          "reason": str(payload.get("reason") or "link_group")})
            state["updated_at"] = now_ts()
            result = {"ok": True, "code": "group_linked",
                      "message": f"剖面 {row.get('剖面编号')} 详情已关联实际受理端点组 {group_no}。",
                      "profile": self._profile_view(row, state, doc)}
        self._stamp_profile_row(int(row["id"]), {"关联端点组": group_no, "端点组编号": group_no})
        return result

    def adopt_version(self, ref: Any, payload: dict[str, Any]) -> dict[str, Any]:
        row = self._require_profile(ref)
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            state = self._state(doc, row)
            group_no = str(_pick(payload, "group_no", "new_group_no", "adopt_group_no", "端点组编号", default="") or "").strip()
            batch_no = _pick(payload, "batch_no", "批次编号")
            if not group_no and batch_no:
                group = next((g for g in doc["groups"] if g.get("source_batch_no") == batch_no and g["kind"] == "revision"), None)
                if group is None:
                    raise WorkflowError("revision_group_not_found", f"批次 {batch_no} 尚未核定出新端点组")
                group_no = group["group_no"]
            group = self._find_group(doc, group_no) if group_no else None
            if group is None:
                raise WorkflowError("group_not_found", f"待采用的新版端点组 {group_no} 不存在")
            ts = now_ts()
            state["adoption"] = {
                "group_no": group["group_no"],
                "from_group_no": state.get("linked_group_no"),
                "batch_no": group.get("source_batch_no") or batch_no,
                "editor": str(_pick(payload, "editor", "编绘人", default="剖面编辑") or "剖面编辑"),
                "submitted_at": ts,
                "note": str(_pick(payload, "note", default="从原接件提交采用新版") or ""),
            }
            state["updated_at"] = ts
            state["submissions"].append({"at": ts, "kind": "adopt_version", "group_no": group["group_no"],
                                         "from_group_no": state["adoption"]["from_group_no"]})
            result = {"ok": True, "code": "version_adopted",
                      "message": (f"剖面 {row.get('剖面编号')} 已从原接件提交采用新版端点组 {group['group_no']}"
                                  f"（{group.get('version_label')}，{fmt_distance(group['distance_m'])} 米）；"
                                  "测绘端两点正式交付以批次回执为准。"),
                      "profile": self._profile_view(row, state, doc)}
        # 事务提交后再镜像通用模块行
        self._stamp_profile_row(int(row["id"]), {"采用新版端点组": group["group_no"], "版本采用时间": ts})
        return result

    def confirm_endpoint(self, ref: Any, payload: dict[str, Any]) -> dict[str, Any]:
        row = self._require_profile(ref)
        code = norm_code(_pick(payload, "point_code", "code", "测点编号"))
        if not code:
            raise WorkflowError("point_code_required", "必须指定确认的端点测点编号")
        received = bool(payload.get("received", True))
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            state = self._state(doc, row)
            ts = now_ts()
            state["confirmations"][code] = {
                "received": received,
                "at": ts if received else None,
                "channel": str(payload.get("channel", "剖面端点确认")),
            }
            state["updated_at"] = ts
            return {"ok": True, "code": "endpoint_confirmed",
                    "message": f"剖面侧已记录端点 {code} 的确认回执（received={received}）。",
                    "confirmations": state["confirmations"],
                    "profile": self._profile_view(row, state, doc)}

    def update_drawing_distance(self, ref: Any, payload: dict[str, Any]) -> dict[str, Any]:
        row = self._require_profile(ref)
        distance = parse_number(_pick(payload, "distance_m", "drawing_distance_m", "图上距离", "距离"))
        if distance is None:
            raise WorkflowError("distance_required", "必须提供修正后的图上距离")
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            state = self._state(doc, row)
            old = state.get("drawing_distance_m")
            state["drawing_distance_m"] = distance
            state["drawing_updated_at"] = now_ts()
            # 改图后旧核对结果失效，必须重新核对
            state["recheck"] = None
            state["updated_at"] = state["drawing_updated_at"]
            result = {"ok": True, "code": "drawing_distance_updated",
                      "message": f"图上距离已由 {fmt_distance(old) if old is not None else '—'} 米修正为 {fmt_distance(distance)} 米；请重新核对距离后再审核。",
                      "drawing_distance_m": distance,
                      "profile": self._profile_view(row, state, doc)}
        self._stamp_profile_row(int(row["id"]), {"图上距离": distance})
        return result

    def recheck_distance(self, ref: Any, payload: dict[str, Any]) -> dict[str, Any]:
        row = self._require_profile(ref)
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            state = self._state(doc, row)
            group_no = str(_pick(payload, "group_no", "端点组编号", default="") or "").strip() \
                or (state.get("adoption") or {}).get("group_no") or state.get("linked_group_no")
            group = self._find_group(doc, group_no) if group_no else None
            if group is None:
                raise WorkflowError("group_not_found", "没有可核对的端点组")
            if payload.get("drawing_distance_m") is not None:
                drawing = parse_number(payload["drawing_distance_m"])
                if drawing is not None:
                    state["drawing_distance_m"] = drawing
                    state["drawing_updated_at"] = now_ts()
            computed = self._group_distance(group)
            drawing = state.get("drawing_distance_m")
            if drawing is None:
                raise WorkflowError("drawing_distance_missing", "图上距离尚未填写，无法核对")
            matched = abs(float(drawing) - computed) <= 0.01
            ts = now_ts()
            state["recheck"] = {"group_no": group["group_no"], "computed_distance_m": computed,
                                "drawing_distance_m": float(drawing), "matched": matched,
                                "checked_at": ts, "by": str(payload.get("by", payload.get("reviewer", "审图员")))}
            state["updated_at"] = ts
            if matched:
                group["status"] = "verified"
                group["verified_at"] = ts
                group["distance_m"] = computed
                group["updated_at"] = ts
            if not matched:
                raise WorkflowError(
                    "distance_recheck_mismatch",
                    f"重新核对不通过：图上距离 {fmt_distance(float(drawing))} 米与整套坐标距离 {fmt_distance(computed)} 米不一致。",
                    {"computed_distance_m": computed, "drawing_distance_m": float(drawing), "group_no": group["group_no"]},
                )
            result = {"ok": True, "code": "distance_rechecked",
                      "message": f"距离重新核对通过：图上 {fmt_distance(float(drawing))} 米 = 端点组 {group['group_no']} 坐标距离 {fmt_distance(computed)} 米。",
                      "recheck": state["recheck"], "group": self._group_view(group),
                      "profile": self._profile_view(row, state, doc)}
        self._stamp_profile_row(int(row["id"]), {"核对距离": computed, "距离已核对": "是"})
        return result

    def submit_profile(self, ref: Any, payload: dict[str, Any]) -> dict[str, Any]:
        """提交接口的版本资格办理：拦截新建剖面引用旧组、混版端点等。"""
        row = self._require_profile(ref)
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            state = self._state(doc, row)
            group, recovery = self._select_review_group(doc, state, payload, for_review=False)
            ts = now_ts()
            submission = {"at": ts, "kind": "submit", "group_no": group["group_no"],
                          "distance_m": group.get("distance_m"), "recovered": recovery.get("recovered"),
                          "recovery_source": recovery.get("recovery_source"),
                          "endpoint_refs": payload.get("endpoint_refs")}
            state["submissions"].append(submission)
            state["updated_at"] = ts
            result = {"ok": True, "code": "profile_submitted",
                      "message": f"剖面 {row.get('剖面编号')} 已按端点组 {group['group_no']}（{fmt_distance(group.get('distance_m') or 0)} 米）提交，版本资格校验通过。",
                      "submission": submission,
                      "profile": self._profile_view(row, state, doc)}
        self._stamp_profile_row(int(row["id"]), {"status": "已提交", "pending": True, "abnormal": False,
                                                 "当前提交端点组": group["group_no"]})
        return result

    def review_profile(self, ref: Any, payload: dict[str, Any]) -> dict[str, Any]:
        """审核接口：按该图的版本资格办理，通过则保存同一套已核对坐标的不可变快照。"""
        row = self._require_profile(ref)
        payload = payload or {}
        decision = str(payload.get("decision") or payload.get("action") or "approve").strip()
        if decision in ("reject", "rejected", "退回", "审核退回", "不通过", "reject_review"):
            return self._reject_review(row, payload)
        if decision not in ("approve", "approved", "审核通过", "通过", "同意", ""):
            raise WorkflowError("unsupported_decision", f"未知审核结论：{decision}")
        reviewer = str(_pick(payload, "reviewer", "审核人", "审图员", default="审图员") or "审图员")

        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            state = self._state(doc, row)
            group, recovery = self._select_review_group(doc, state, payload, for_review=True)

            computed = self._group_distance(group)
            group["distance_m"] = computed

            drawing = parse_number(payload.get("drawing_distance_m"))
            if drawing is None:
                drawing = state.get("drawing_distance_m")
            switch_version = state.get("linked_group_no") and group["group_no"] != state.get("linked_group_no")
            recheck = state.get("recheck") or {}
            recheck_valid = (
                recheck.get("matched")
                and recheck.get("group_no") == group["group_no"]
                and abs(float(recheck.get("computed_distance_m", -1)) - computed) <= 0.01
            )
            if drawing is not None and abs(float(drawing) - computed) > 0.01:
                raise WorkflowError(
                    "drawing_distance_mismatch",
                    f"图上距离 {fmt_distance(float(drawing))} 米与端点组 {group['group_no']} 整套坐标距离 "
                    f"{fmt_distance(computed)} 米冲突；仍显示旧距离的图不能按新组批准，请修正图上距离并重新核对。",
                    {"code": "drawing_distance_mismatch", "drawing_distance_m": float(drawing),
                     "group_distance_m": computed, "group_no": group["group_no"],
                     "version_switch": bool(switch_version), "recheck_required": True},
                )
            if switch_version and not recheck_valid:
                raise WorkflowError(
                    "distance_recheck_required",
                    f"改用新整套坐标组 {group['group_no']}（{fmt_distance(computed)} 米）必须先修正图上距离并重新核对；"
                    "当前没有该组的有效核对记录，不能批准。",
                    {"group_no": group["group_no"], "group_distance_m": computed,
                     "linked_group_no": state.get("linked_group_no"), "recheck_required": True},
                )

            # 审核通过即确认整套坐标已核对；快照追加且不可变
            doc["counters"]["review"] += 1
            review_id = f"RV-{doc['counters']['review']:04d}"
            ts = now_ts()
            coords = [{"point_code": ep["point_code"], "x": ep["x"], "y": ep["y"]}
                      for ep in group["endpoints"]]
            snapshot = {
                "review_id": review_id,
                "decision": "approved",
                "reviewer": reviewer,
                "approved_at": ts,
                "profile_id": int(row["id"]),
                "profile_no": row.get("剖面编号", state.get("profile_no", "")),
                "project": group["project"],
                "group_no": group["group_no"],
                "kind": group.get("kind"),
                "version_label": group.get("version_label"),
                "coordinate_system": group.get("coordinate_system", "同一坐标系"),
                "coords": coords,
                "distance_m": computed,
                "drawing_distance_m": float(drawing) if drawing is not None else None,
                "recovered": bool(recovery.get("recovered")),
                "recovery_source": recovery.get("recovery_source"),
                "source_batch_no": group.get("source_batch_no"),
                "based_on_group_no": group.get("based_on_group_no"),
                "message": f"审核通过：两端同属 {group['group_no']}（{group.get('version_label')}）同一套已核对坐标，"
                          f"实际保存距离 {fmt_distance(computed)} 米。",
            }
            state["snapshots"].append(snapshot)
            state["review"] = snapshot
            state["last_error"] = None
            state["updated_at"] = ts
            group["status"] = "verified"
            group["verified_at"] = group.get("verified_at") or ts
            group["approvals"].append({"review_id": review_id, "profile_id": int(row["id"]), "at": ts})

            stamps = {
                "status": "已审核", "pending": False, "abnormal": False,
                "审核结论": "审核通过", "审核人": reviewer, "审核时间": ts,
                "实际采用端点组": group["group_no"],
                "实际采用坐标版本": group.get("version_label", ""),
                "实际采用距离": computed,
                "实际采用坐标": coords,
                "审核快照": snapshot,
                "关联端点组": state.get("linked_group_no") or group["group_no"],
                "图上距离": float(drawing) if drawing is not None else computed,
            }
            review_result = {"ok": True, "code": "review_approved", "message": snapshot["message"],
                             "review": snapshot, "stamps": stamps}
        # 工作流文档提交后再镜像通用剖面行（独立事务，避免嵌套写锁）
        self._stamp_profile_row(int(row["id"]), review_result.pop("stamps"))
        detail = self.profile_detail(int(row["id"]))
        review_result["profile"] = detail["profile"]
        return review_result

    def _reject_review(self, row: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        reviewer = str(_pick(payload, "reviewer", "审核人", default="审图员") or "审图员")
        reason = str(_pick(payload, "reason", "remark", "意见", default="审核退回") or "审核退回")
        with store.edit(self.MODULE) as records:
            doc = self._doc(records)
            state = self._state(doc, row)
            ts = now_ts()
            review = {"review_id": f"RV-RJ-{len(state['snapshots']) + 1}", "decision": "rejected",
                      "reviewer": reviewer, "at": ts, "reason": reason}
            state["review"] = review
            state["updated_at"] = ts
            result = {"ok": True, "code": "review_rejected", "message": f"审核已退回：{reason}",
                      "review": review, "row": row}
        self._stamp_profile_row(int(row["id"]), {"status": "已提交", "审核结论": "退回补充",
                                                  "审核意见": reason, "审核人": reviewer, "审核时间": ts})
        detail = self.profile_detail(int(row["id"]))
        result["profile"] = detail["profile"]
        result.pop("row", None)
        return result

    # ---- 选择/核对候选组（审核与提交共用） --------------------------------

    def _require_profile(self, ref: Any) -> dict[str, Any]:
        row = self.resolve_profile_row(ref)
        if row is None:
            raise WorkflowError("profile_not_found", f"剖面 {ref} 不存在")
        return row

    def _find_group(self, doc: dict[str, Any], group_no: str) -> dict[str, Any] | None:
        return next((g for g in doc["groups"] if g["group_no"] == str(group_no)), None)

    def _group_distance(self, group: dict[str, Any]) -> float:
        return self._group_distance_from_endpoints(group.get("endpoints", []))

    @staticmethod
    def _group_distance_from_endpoints(endpoints: list[dict[str, Any]]) -> float:
        if len(endpoints) >= 2:
            first, second = endpoints[0], endpoints[1]
            if first.get("x") is not None and first.get("y") is not None \
                    and second.get("x") is not None and second.get("y") is not None:
                return coord_distance((float(first["x"]), float(first["y"])),
                                      (float(second["x"]), float(second["y"])))
        return 0.0

    def _check_legacy_ownership(self, state: dict[str, Any], group: dict[str, Any]) -> None:
        owner = group.get("registered_for_profile_id")
        if group.get("grandfathered") and owner and int(owner) != int(state["profile_id"]):
            raise WorkflowError(
                "old_group_forbidden_new_profile",
                f"旧坐标端点组 {group['group_no']}（{group.get('version_label')}，"
                f"{fmt_distance(float(group.get('distance_m') or 0))} 米）是已为原剖面 "
                f"{group.get('registered_for_profile_no') or owner} 登记的接件，25 米坐标仅获准用于那份已登记端点组的原图；"
                "新建剖面不得引用旧的 25 米端点组，也不能据此开具旧坐标回执。",
                {"code": "old_group_forbidden_new_profile", "group_no": group["group_no"],
                 "group_distance_m": group.get("distance_m"),
                 "registered_for_profile_id": owner,
                 "registered_for_profile_no": group.get("registered_for_profile_no"),
                 "profile_id": state["profile_id"]},
            )

    def _profile_confirmation_gap(self, state: dict[str, Any], group: dict[str, Any]) -> list[str]:
        confirmed = {norm_code(c) for c, info in (state.get("confirmations") or {}).items()
                     if isinstance(info, dict) and info.get("received")}
        return [ep["point_code"] for ep in group.get("endpoints", [])
                if norm_code(ep["point_code"]) not in confirmed]

    def _reconcile(self, doc: dict[str, Any], state: dict[str, Any],
                   group: dict[str, Any]) -> tuple[dict[str, Any], bool, str | None]:
        """返回 (可用组, 是否从原接件找回, 来源组号)。无法找回则报错，绝不造接件。"""
        def complete(g: dict[str, Any]) -> bool:
            return all(ep.get("x") is not None and ep.get("y") is not None and ep.get("delivered")
                       for ep in g.get("endpoints", []))

        gap = self._profile_confirmation_gap(state, group)
        if complete(group):
            # 测绘端两点均已正式交付：即使剖面侧确认只到一个，也以原接件组记录找回完整组
            recovered = bool(gap)
            return group, recovered, (group["group_no"] if recovered else None)

        missing = [ep["point_code"] for ep in group.get("endpoints", [])
                   if ep.get("x") is None or ep.get("y") is None or not ep.get("delivered")]
        # 源端本组第二点确实未交付：沿剖面关联接件 / 登记归属 / 改组血缘寻找既有完整组
        candidates: list[dict[str, Any]] = []
        linked = state.get("linked_group_no")
        if linked:
            g = self._find_group(doc, linked)
            if g and g is not group:
                candidates.append(g)
        for g in doc["groups"]:
            if g is group:
                continue
            if g.get("registered_for_profile_id") == state["profile_id"] and g not in candidates:
                candidates.append(g)
            lineage = group.get("based_on_group_no")
            if lineage and g["group_no"] == lineage and g not in candidates:
                candidates.append(g)
        for cand in candidates:
            if complete(cand):
                return cand, True, cand["group_no"]
        raise WorkflowError(
            "same_group_confirmation_missing",
            f"这份图还缺同组确认：端点组 {group['group_no']} 的同组端点 {('、'.join(missing) or '?')} "
            "在测绘源端没有正式交付记录；不能补造同组接件，也不能呈现已批准的混版距离。",
            {"code": "same_group_confirmation_missing", "group_no": group["group_no"],
             "missing_points": missing, "recoverable": False},
        )

    def _resolve_refs_set(self, doc: dict[str, Any], state: dict[str, Any],
                          refs: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        """显式端点引用（可能跨组）：同组校验，混版直接给出缺同组点与混算距离。"""
        resolved: list[dict[str, Any]] = []
        source_of: dict[str, str] = {}
        for ref in refs:
            code = norm_code(ref.get("point_code") or ref.get("code") or ref.get("测点编号"))
            gno = ref.get("group_no") or ref.get("group") or ref.get("端点组编号")
            if gno:
                g = self._find_group(doc, str(gno))
                if g is None:
                    raise WorkflowError("group_not_found", f"引用的端点组 {gno} 不存在")
                ep = next((e for e in g["endpoints"] if norm_code(e["point_code"]) == code), None)
                if ep is None:
                    raise WorkflowError("endpoint_not_in_group",
                                        f"端点 {code} 不属于端点组 {gno}",
                                        {"point_code": code, "group_no": gno})
                resolved.append({"point_code": code, "x": ep["x"], "y": ep["y"],
                                 "delivered": ep.get("delivered", True), "source_group": g["group_no"]})
                source_of[code] = g["group_no"]
            else:
                x = parse_number(ref.get("x") or ref.get("坐标X"))
                y = parse_number(ref.get("y") or ref.get("坐标Y"))
                if x is None or y is None:
                    raise WorkflowError("endpoint_coords_missing", f"端点 {code} 坐标不完整")
                source = str(ref.get("source_group") or ref.get("source") or "inline")
                resolved.append({"point_code": code, "x": x, "y": y, "delivered": True, "source_group": source})
                source_of[code] = source

        sources = list(dict.fromkeys(r["source_group"] for r in resolved))
        if len(sources) <= 1:
            gno = sources[0] if sources else state.get("linked_group_no")
            group = self._find_group(doc, gno) if gno else None
            if group is not None:
                self._check_legacy_ownership(state, group)
                group, recovered, source = self._reconcile(doc, state, group)
                return group, {"recovered": recovered, "recovery_source": source}
            # 纯内联同组坐标：构造临时组（仅用于本次审核）
            endpoints = [{"point_code": r["point_code"], "x": r["x"], "y": r["y"], "delivered": True}
                         for r in resolved]
            transient = {"group_no": str(payload_group_no(refs)) or "INLINE", "kind": "inline",
                         "version_label": "内联坐标组", "coordinate_system": "同一坐标系",
                         "endpoints": endpoints, "distance_m": self._group_distance_from_endpoints(endpoints),
                         "grandfathered": False, "registered_for_profile_id": None, "approvals": []}
            return transient, {"recovered": False, "recovery_source": None}

        # 跨组混版：计算混算距离并定位每个组缺失的同组端点
        ordered = sorted(resolved, key=lambda r: r["point_code"])
        if len(ordered) >= 2:
            # 剖面端点顺序通常是 P1(起点) -> P2(终点)，按编号恢复顺序计算混算距离
            by_code = {r["point_code"]: r for r in resolved}
            seq = [by_code[c] for c in ("P1", "P2") if c in by_code]
            if len(seq) < 2:
                seq = ordered[:2]
            would_be = coord_distance((seq[0]["x"], seq[0]["y"]), (seq[1]["x"], seq[1]["y"]))
        else:
            would_be = None

        missing_by_group: list[dict[str, Any]] = []
        for gno in sources:
            g = self._find_group(doc, gno)
            if g is None:
                continue
            represented = {norm_code(r["point_code"]) for r in resolved if r["source_group"] == gno}
            missing = [ep["point_code"] for ep in g["endpoints"]
                        if norm_code(ep["point_code"]) not in represented]
            if missing:
                missing_by_group.append({"group_no": gno, "kind": g.get("kind"),
                                          "version_label": g.get("version_label"),
                                          "missing_points": missing})
        # 顶层 missing_points 优先给出改组（revision）缺失的同组伙伴（叙事中的 P1）
        revision_missing = [m for item in missing_by_group if item.get("kind") == "revision"
                            for m in item["missing_points"]]
        other_missing = [m for item in missing_by_group if item.get("kind") != "revision"
                         for m in item["missing_points"] if m not in revision_missing]
        missing_points = revision_missing + other_missing
        primary = missing_points[0] if missing_points else "同组伙伴"
        group_desc = "；".join(
            f"{item['group_no']} 缺 {'、'.join(item['missing_points'])}" for item in missing_by_group
        ) or "无法归组"
        msg = (f"混版距离不能批准：提交端点来自不同坐标套组，审核响应明确缺少同组 {primary}"
               f"（{group_desc}）；旧 P1=(0,0) 与新 P2=(29,0) 这类跨套组混算约为 "
               f"{fmt_distance(would_be)} 米，两端不属于同一套已核对坐标，系统不会保存该混版距离。")
        raise WorkflowError(
            "mixed_version_missing_same_group", msg,
            {"code": "mixed_version_missing_same_group",
             "missing_points": missing_points,
             "missing_same_group": missing_by_group,
             "would_be_distance_m": would_be,
             "sources": sources,
             "groups": [self._group_view(self._find_group(doc, gno)) for gno in sources
                        if self._find_group(doc, gno) is not None],
             "candidate_coords": [{"point_code": r["point_code"], "x": r["x"], "y": r["y"],
                                   "source_group": r["source_group"]} for r in resolved]},
        )

    def _select_review_group(self, doc: dict[str, Any], state: dict[str, Any],
                            payload: dict[str, Any], *, for_review: bool) -> tuple[dict[str, Any], dict[str, Any]]:
        refs = payload.get("endpoint_refs") or payload.get("refs")
        if not refs:
            # 审核请求未带引用时，沿用该剖面最近一次提交携带的端点引用
            for sub in reversed(state.get("submissions", [])):
                if sub.get("endpoint_refs"):
                    refs = sub["endpoint_refs"]
                    break
        if refs:
            if not isinstance(refs, list):
                raise WorkflowError("bad_request", "endpoint_refs 必须是列表")
            return self._resolve_refs_set(doc, state, refs)

        group_no = str(_pick(payload, "group_no", "group", "group_id", "端点组编号", "端点组",
                              "端点组号", "组编号", "采用组", default="") or "").strip()
        if not group_no and payload.get("adopt_new"):
            group_no = (state.get("adoption") or {}).get("group_no") or ""
        if not group_no:
            group_no = state.get("linked_group_no") or ""
        if not group_no:
            raise WorkflowError("no_endpoint_group",
                                "该剖面尚未关联实际受理的端点组，提交及审核均须按端点组版本资格办理")
        group = self._find_group(doc, group_no)
        if group is None:
            raise WorkflowError("group_not_found", f"端点组 {group_no} 不存在")
        self._check_legacy_ownership(state, group)
        group, recovered, source = self._reconcile(doc, state, group)
        return group, {"recovered": recovered, "recovery_source": source}

    # ---- 视图 -------------------------------------------------------------

    def _receipt_view(self, r: dict[str, Any]) -> dict[str, Any]:
        return dict(r)

    def _group_view(self, g: dict[str, Any]) -> dict[str, Any]:
        view = dict(g)
        view["distance_label"] = f"{fmt_distance(float(g.get('distance_m') or 0))}米"
        view["complete"] = all(ep.get("x") is not None and ep.get("y") is not None
                              and ep.get("delivered") for ep in g.get("endpoints", []))
        return view

    def _batch_view(self, doc: dict[str, Any], batch_no: str) -> dict[str, Any]:
        b = next(b for b in doc["batches"] if b["batch_no"] == batch_no)
        receipts = [r for r in doc["receipts"] if r["batch_no"] == batch_no]
        accepted = [r for r in receipts if r["status"] == "accepted"]
        supplement = [r for r in receipts if r["status"] == "needs_supplement"]
        return {
            **b,
            "receipt_count": len(receipts),
            "accepted_count": len(accepted),
            "supplement_count": len(supplement),
            "usable_point_codes": [r["point_code"] for r in accepted],
            "supplement_point_codes": [r["point_code"] for r in supplement],
            "receipts": [self._receipt_view(r) for r in receipts],
            "summary": (f"批次 {batch_no}：P1/P2 等 {len(accepted)} 点回执已放行可取用"
                        + (f"；{'、'.join(r['point_code'] for r in supplement)} 需补测" if supplement else "")),
        }

    def _profile_view(self, row: dict[str, Any], state: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
        linked = self._find_group(doc, state.get("linked_group_no") or "") if state.get("linked_group_no") else None
        adoption_group = self._find_group(doc, (state.get("adoption") or {}).get("group_no") or "") \
            if state.get("adoption") else None
        return {
            "row": row,
            "profile_id": int(row["id"]),
            "profile_no": row.get("剖面编号", state.get("profile_no")),
            "status": row.get("status"),
            "endpoint_codes": state.get("endpoint_codes", []),
            "drawing_distance_m": state.get("drawing_distance_m"),
            "linked_group_no": state.get("linked_group_no"),
            "linked_group": self._group_view(linked) if linked else None,
            "adoption": state.get("adoption"),
            "adoption_group": self._group_view(adoption_group) if adoption_group else None,
            "confirmations": state.get("confirmations", {}),
            "recheck": state.get("recheck"),
            "submissions": state.get("submissions", []),
            "review": state.get("review"),
            "snapshots": state.get("snapshots", []),
            "last_error": state.get("last_error"),
            "updated_at": state.get("updated_at"),
        }


def payload_group_no(refs: list[dict[str, Any]]) -> str | None:
    for ref in refs:
        gno = ref.get("group_no") or ref.get("group")
        if gno:
            return str(gno)
    return None


workflow = SurveyGroupWorkflow()
