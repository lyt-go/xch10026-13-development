# 岩土工程勘察数据管理系统

岩土工程师、钻探技师和试验员共同管理勘察钻孔数据，记录岩土样品试验结果，核验地层分层后按勘察规范编制报告。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 项目登记 | `project_register` | 勘察项目 | 项目编号、项目名称、工程地点 |
| 钻孔记录 | `borehole_record` | 钻孔档案 | 钻孔编号、所属项目、钻孔深度 |
| 地层划分 | `stratum_layer` | 地层记录 | 所属钻孔、层序编号、层底深度 |
| 土样采集 | `soil_sample` | 土样档案 | 样品编号、取样钻孔、取样深度 |
| 室内试验 | `lab_test` | 试验记录 | 试验编号、样品编号、试验项目 |
| 原位测试 | `in_situ_test` | 测试记录 | 测试编号、测试钻孔、测试类型 |
| 岩样鉴定 | `rock_sample` | 岩样档案 | 岩样编号、取样钻孔、岩石名称 |
| 水文观测 | `groundwater_obs` | 水文记录 | 钻孔编号、初见水位、稳定水位 |
| 钻探日志 | `drilling_log` | 钻探记录 | 钻孔编号、钻进回次、进尺深度 |
| 测绘布点 | `survey_point` | 测点档案 | 测点编号、所属项目、坐标X |
| 剖面图编绘 | `profile_section` | 剖面资料 | 剖面编号、所属项目、剖面起点 |
| 承载力分析 | `bearing_capacity` | 分析结果 | 分析对象、持力层深度、承载力特征值 |
| 物探测试 | `seismic_survey` | 物探数据 | 测线编号、测试方法、测线长度 |
| 参数统计 | `parameter_stat` | 统计成果 | 统计范围、参数名称、样本数量 |
| 勘察报告 | `survey_report` | 报告编制 | 报告编号、所属项目、报告章节 |
| 质量审查 | `quality_check` | 审查记录 | 审查对象、审查类型、审查标准 |
| 仪器标定 | `equipment_calib` | 标定记录 | 仪器名称、仪器编号、标定日期 |
| 数据归档 | `data_archive` | 归档档案 | 归档对象、归档类型、数据量 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 成组复测与剖面版本资格（专项工作流）

针对“一段剖面的多个端点一起复测”的场景，新增了成组复测领域工作流
（`app/services/survey_workflow.py` + `app/routers/survey_workflow.py`），
前端入口为导航栏「成组复测」（`/group-survey`，`frontend/src/views/GroupSurveyView.vue`）。
通用资源接口同样兼容：`POST /api/survey_point` 的 `values.points` 批量载荷会分派到批次提交；
`POST /api/profile_section/{id}/actions` 的 `审核通过/提交剖面` 在剖面已纳入工作流时
携带 `params.group_no / endpoint_refs` 走同一套版本资格规则。

核心接口（业务失败统一 HTTP 200 + `{ ok:false, code, message, details }`）：

| 操作 | 方法与路径 |
| --- | --- |
| 批量提交 P1/P2/P3（逐点回执） | `POST /api/survey-batches`（别名 `/api/survey-batch`、`/api/survey_point/batch`） |
| 批次与逐点回执列表 / 详情 | `GET /api/survey-batches`、`GET /api/survey-batches/{batch_no}`、`GET /api/survey-receipts` |
| 原批次只重提缺项测点（幂等） | `POST /api/survey-batches/{batch_no}/resubmit`（支持 `Idempotency-Key` 头） |
| 同次 P1/P2 改组核定 | `POST /api/survey-batches/{batch_no}/approve-group` |
| 登记受理端点组（原接件/新套组） | `POST /api/endpoint-groups` |
| 整套坐标与距离核对 | `POST /api/endpoint-groups/{group_no}/verify` |
| 记录端点正式交付 / 单端点生效 | `POST /api/endpoint-groups/{group_no}/deliver`、`.../endpoints/{code}/deliver` |
| 剖面详情（关联实际受理组+快照） | `GET /api/profile-sections/{ref}` |
| 关联组 / 从原接件采用新版 | `POST /api/profile-sections/{ref}/link-group`、`/adopt` |
| 记录单点确认（可只确认一个） | `POST /api/profile-sections/{ref}/confirm-endpoint` |
| 修正图上距离 / 改图后重新核对 | `POST .../drawing-distance`、`POST .../recheck-distance` |
| 提交（版本资格）/ 审核通过 | `POST .../submit`、`POST .../review`（别名 `/approve`、`/api/profile_section/{id}/review`） |

业务规则（与验收叙事一一对应，`backend/tests/test_group_survey.py` 全部覆盖）：

1. 批量提交逐点出回执；坐标缺项（如 P3 漏填坐标Y）只把该点标记为「缺项待补测」，
   不影响 P1/P2 与其他剖面。
2. 旧 25 米组 `P1=(0,0)、P2=(25,0)` 是已为原剖面登记的原接件，对该原图始终有效；
   新建剖面引用旧组在提交/审核时返回 `old_group_forbidden_new_profile`，不开旧坐标回执。
3. 新 28 米组 `P1=(1,0)、P2=(29,0)` 必须整套核对；在仍显示 25 米的图上按新组审核返回
   `drawing_distance_mismatch`，修正图上距离并 `recheck-distance` 后才批准保存 28 米。
4. 剖面侧只收到一个端点确认、但测绘端两点均已交付时，审核从原接件组找回完整组
   （响应 `review.recovered=true`）；源端第二点确未交付则返回
   `same_group_confirmation_missing`，且不会补造任何接件。
5. 跨套组混版（旧 P1=(0,0) + 仅生效的新 P2=(29,0)）返回
   `mixed_version_missing_same_group`，`details.missing_points=["P1"]`、
   `would_be_distance_m=29`，不生成已批准快照。
6. 审核通过追加不可变快照（坐标、距离、组号、审核人、时间、找回来源）；
   旧图审定后随时可经剖面详情/通用详情核对当时坐标与距离。
7. 原批次补测按 `(批次, 测点)` 原地更新回执号；相同幂等键重试返回回放，
   批次、回执、已核定 P1/P2 均不重复写入；放行的 P3 可被后续以 P3 为端点的新剖面引用。

运行场景验收（会自动拉起临时 uvicorn 与临时数据库）：

```bash
cd backend
.venv/bin/python -m pytest tests/ -q
```

前端类型检查与构建：

```bash
cd frontend && npm run build
```
