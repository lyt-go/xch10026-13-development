<template>
  <section class="page group-survey" data-testid="group-survey-page">
    <header class="page-head">
      <div>
        <h2>成组复测与剖面版本资格</h2>
        <p class="page-desc">
          测绘员批量提交 P1/P2/P3 并取得逐点回执；端点组整套核对后供剖面采用。
          审核按该图实际受理的端点组办理：同组一套坐标、距离重新核对、旧接件仅对原原图有效。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn accent" data-testid="demo-init" type="button" :disabled="busy" @click="runDemo">
          {{ busy ? '办理中…' : '一键载入叙事示例' }}
        </button>
        <button class="btn primary" data-testid="refresh-all" type="button" @click="reloadAll">刷新列表</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card"><span class="stat-label">测绘批次</span><strong class="stat-value">{{ batches.length }}</strong></article>
      <article class="stat-card"><span class="stat-label">逐点回执</span><strong class="stat-value">{{ receipts.length }}</strong></article>
      <article class="stat-card"><span class="stat-label">受理端点组</span><strong class="stat-value">{{ groups.length }}</strong></article>
      <article class="stat-card"><span class="stat-label">已审核快照</span><strong class="stat-value">{{ snapshotCount }}</strong></article>
    </div>

    <p v-if="notice" class="notice" :class="noticeOk ? 'notice-ok' : 'notice-err'" data-testid="notice">
      {{ notice }}
    </p>

    <!-- 1. 批量提交 -->
    <div class="panel">
      <h3>① 成组复测批量提交（逐点回执）</h3>
      <div class="analysis-form">
        <label>所属项目
          <input v-model="batchForm.project" data-testid="batch-project" placeholder="如：P1P2剖面复测项目" />
        </label>
        <label>测绘员
          <input v-model="batchForm.submitter" data-testid="batch-submitter" placeholder="测绘员" />
        </label>
        <label>批次编号（可空，自动生成）
          <input v-model="batchForm.batch_no" data-testid="batch-no" placeholder="B-20261203-001" />
        </label>
        <button class="btn" type="button" @click="fillExample">填入叙事坐标</button>
        <button class="btn primary" data-testid="submit-batch" type="button" :disabled="busy" @click="submitBatch">
          批量提交 P1/P2/P3
        </button>
      </div>
      <div class="point-editor">
        <div v-for="(p, idx) in batchForm.points" :key="idx" class="point-row">
          <input v-model="p.code" class="code-input" :data-testid="`batch-code-${idx}`" placeholder="测点编号 P1" />
          <input v-model="p.x" :data-testid="`batch-x-${idx}`" placeholder="坐标X" />
          <input v-model="p.y" :data-testid="`batch-y-${idx}`" placeholder="坐标Y（P3 可留空模拟漏填）" />
          <button class="link" type="button" @click="batchForm.points.splice(idx, 1)">移除</button>
        </div>
        <button class="btn ghost" type="button" @click="batchForm.points.push({ code: '', x: '', y: '' })">+ 增加测点</button>
      </div>
      <div v-if="lastBatchResult" class="result-box" data-testid="batch-result">
        <strong>{{ lastBatchResult.message }}</strong>
        <table class="data-table mini-table">
          <thead><tr><th>测点</th><th>回执号</th><th>逐点结论</th><th>缺项</th><th>何时可取用</th></tr></thead>
          <tbody>
            <tr v-for="pr in lastBatchResult.point_results" :key="pr.point_code || pr.code">
              <td>{{ pr.point_code || '—' }}</td>
              <td>{{ pr.receipt_no || '—' }}</td>
              <td>
                <span :class="pr.ok ? 'badge badge-ok' : 'badge badge-warn'">{{ pr.status_label || pr.message }}</span>
              </td>
              <td>{{ (pr.missing_fields || []).join('、') || '—' }}</td>
              <td>{{ pr.available_at || '需补测，暂不可供剖面采用' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 2. 批次与逐点回执列表 -->
    <div class="panel">
      <h3>② 测绘列表：批次与逐点回执（含补测重试）</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr><th>批次</th><th>项目</th><th>提交人</th><th>回执概览</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="b in batches" :key="b.batch_no" :data-testid="`batch-row-${b.batch_no}`">
              <td>
                <button class="link" type="button" @click="toggleBatch(b.batch_no)">{{ b.batch_no }}</button>
                <div class="muted small">{{ b.created_at }}</div>
              </td>
              <td>{{ b.project }}</td>
              <td>{{ b.submitter }}</td>
              <td>
                <span class="badge badge-ok">放行 {{ b.accepted_count }}</span>
                <span v-if="b.supplement_count" class="badge badge-warn">待补测 {{ b.supplement_count }}</span>
                <div class="muted small">{{ b.summary }}</div>
              </td>
              <td class="row-actions">
                <input v-model="groupNoDraft[b.batch_no]" class="mini-input" :placeholder="`新组号 EG-NEW-${b.batch_no}`" />
                <button class="link" type="button" @click="approveGroup(b)">改组核定 P1/P2</button>
              </td>
            </tr>
            <tr v-if="!batches.length"><td colspan="5" class="empty-state">暂无批次，先在上方批量提交</td></tr>
          </tbody>
        </table>
      </div>

      <div v-for="no in expandedBatches" :key="`detail-${no}`" class="receipt-block" :data-testid="`receipts-${no}`">
        <h4>批次回执 — {{ no }}</h4>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr><th>回执号</th><th>测点</th><th>坐标 (X, Y)</th><th>状态</th><th>正式交付/可取用</th><th>原批次补测</th></tr>
            </thead>
            <tbody>
              <tr v-for="r in receiptsByBatch[no] || []" :key="r.receipt_no">
                <td>{{ r.receipt_no }}<div class="muted small">第 {{ r.attempt }} 次</div></td>
                <td>{{ r.point_code }}</td>
                <td>{{ r.x ?? '—' }}, {{ r.y ?? '—' }}</td>
                <td><span :class="r.status === 'accepted' ? 'badge badge-ok' : 'badge badge-warn'">{{ r.status_label }}</span>
                  <div v-if="r.missing_fields?.length" class="error-text small">缺：{{ r.missing_fields.join('、') }}</div>
                </td>
                <td>
                  {{ r.delivered ? '已正式交付' : '未交付' }}<br />
                  <span class="muted small">{{ r.available_at || '—' }}</span>
                </td>
                <td>
                  <template v-if="r.status !== 'accepted'">
                    <input v-model="supplementDraft[`${no}:${r.point_code}:x`]" class="mini-input" placeholder="补测 X" />
                    <input v-model="supplementDraft[`${no}:${r.point_code}:y`]" class="mini-input" placeholder="补测 Y" />
                    <button class="btn primary tiny" type="button" @click="resubmit(no, r.point_code)">提交补测</button>
                  </template>
                  <span v-else class="muted small">回执已放行，保持原样</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- 3. 端点组 -->
    <div class="panel">
      <h3>③ 实际受理的端点组（同一套坐标 · 整套距离核对）</h3>
      <div class="analysis-form">
        <label>组号<input v-model="groupForm.group_no" placeholder="EG-OLD-DEMO（可空）" /></label>
        <label>项目<input v-model="groupForm.project" placeholder="所属项目" /></label>
        <label>类型
          <select v-model="groupForm.kind">
            <option value="original_intake">原接件（原图登记）</option>
            <option value="revision">改组新套组</option>
            <option value="manual">手工登记</option>
          </select>
        </label>
        <label>版本标注<input v-model="groupForm.version_label" placeholder="如：25米旧组" /></label>
        <label>关联剖面ID/编号<input v-model="groupForm.profile_ref" placeholder="可空" /></label>
        <button class="btn primary" type="button" @click="registerGroup">登记端点组</button>
      </div>
      <div class="point-editor">
        <div v-for="(p, idx) in groupForm.endpoints" :key="idx" class="point-row">
          <input v-model="p.code" class="code-input" placeholder="端点 P1" />
          <input v-model="p.x" placeholder="X" />
          <input v-model="p.y" placeholder="Y" />
          <label class="check-line"><input type="checkbox" v-model="p.delivered" /> 已正式交付</label>
          <button class="link" type="button" @click="groupForm.endpoints.splice(idx, 1)">移除</button>
        </div>
        <button class="btn ghost" type="button" @click="groupForm.endpoints.push({ code: '', x: '', y: '', delivered: true })">+ 端点</button>
      </div>
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th>组号</th><th>类型/版本</th><th>端点坐标</th><th>距离</th><th>状态</th><th>归属原图</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="g in groups" :key="g.group_no" :data-testid="`group-row-${g.group_no}`">
              <td>{{ g.group_no }}</td>
              <td>{{ kindLabel(g.kind) }}<div class="muted small">{{ g.version_label }}</div></td>
              <td>
                <span v-for="e in g.endpoints" :key="e.point_code" class="coord-chip"
                      :class="{ 'coord-missing': !e.delivered }">
                  {{ e.point_code }}({{ e.x }},{{ e.y }}){{ e.delivered ? '' : '·未交付' }}
                </span>
              </td>
              <td><strong>{{ g.distance_label || g.distance_m }} 米</strong></td>
              <td><span :class="g.status === 'verified' ? 'badge badge-ok' : 'badge badge-warn'">
                {{ g.status === 'verified' ? '已核对' : '已接件' }}
              </span></td>
              <td>{{ g.registered_for_profile_no || '—' }}</td>
              <td class="row-actions">
                <button class="link" type="button" @click="verifyGroup(g.group_no)">整套核对</button>
                <button class="link" type="button" @click="deliverGroup(g.group_no)">记正式交付</button>
              </td>
            </tr>
            <tr v-if="!groups.length"><td colspan="7" class="empty-state">暂无端点组</td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 4. 剖面详情与审核 -->
    <div class="panel">
      <h3>④ 剖面详情关联端点组 · 提交与审核的版本资格</h3>
      <div class="filter-bar">
        <label class="filter-item"><span>剖面 ID 或剖面编号</span>
          <input v-model="profileRef" data-testid="profile-ref" placeholder="如 4 或 PROF-ORIG-DEMO" />
        </label>
        <button class="btn primary" data-testid="load-profile" type="button" @click="loadProfile()">打开剖面详情</button>
      </div>

      <div v-if="profile" class="profile-detail" data-testid="profile-detail">
        <div class="detail-grid2">
          <div><label>剖面</label><span>{{ profile.profile_no }}（id={{ profile.profile_id }}）· 行状态 {{ profile.status }}</span></div>
          <div><label>端点</label><span>{{ profile.endpoint_codes.join('、') }}</span></div>
          <div><label>图上距离</label><span>{{ profile.drawing_distance_m ?? '—' }} 米</span></div>
          <div><label>实际受理端点组</label><span>{{ profile.linked_group_no || '—' }}
            <em v-if="profile.linked_group" class="muted">（{{ profile.linked_group.distance_label }}，{{ profile.linked_group.status === 'verified' ? '已核对' : '已接件' }}）</em>
          </span></div>
          <div><label>采用新版</label><span>{{ profile.adoption?.group_no || '未提交采用' }}</span></div>
          <div><label>剖面侧确认</label>
            <span v-for="code in profile.endpoint_codes" :key="code" class="confirm-chip"
                  :class="profile.confirmations?.[code]?.received ? 'badge badge-ok' : 'badge badge-warn'">
              {{ code }}{{ profile.confirmations?.[code]?.received ? '已确认' : '未收到' }}
            </span>
          </div>
          <div><label>距离核对</label>
            <span v-if="profile.recheck" :class="profile.recheck.matched ? 'ok-text' : 'error-text'">
              {{ profile.recheck.group_no }}：图上 {{ profile.recheck.drawing_distance_m }} / 组算 {{ profile.recheck.computed_distance_m }}
              {{ profile.recheck.matched ? '✓ 一致' : '✗ 不一致' }}
            </span>
            <span v-else class="muted">尚无有效核对</span>
          </div>
          <div><label>审核快照</label><span>{{ profile.snapshots.length }} 份</span></div>
        </div>

        <div class="action-grid">
          <label>关联/审核用组
            <select v-model="selectedGroupNo" data-testid="selected-group">
              <option value="">（用剖面当前关联组）</option>
              <option v-for="g in groups" :key="g.group_no" :value="g.group_no">
                {{ g.group_no }} · {{ g.version_label }} · {{ g.distance_label }}米
              </option>
            </select>
          </label>
          <label>修正图上距离（米）
            <input v-model="drawingInput" data-testid="drawing-distance" placeholder="如 28" />
          </label>
        </div>
        <div class="button-row">
          <button class="btn" type="button" @click="actLink">关联该组</button>
          <button class="btn" type="button" @click="actAdopt">从原接件采用新版</button>
          <button class="btn" type="button" @click="actConfirm('P1')">记录 P1 确认</button>
          <button class="btn" type="button" @click="actConfirm('P2')">记录 P2 确认</button>
          <button class="btn" type="button" @click="actDrawing">修正图上距离</button>
          <button class="btn" type="button" @click="actRecheck">重新核对距离</button>
          <button class="btn" type="button" @click="actSubmit">提交剖面</button>
          <button class="btn primary" data-testid="review-linked" type="button" @click="actReview(false)">审核通过（按当前关联组）</button>
          <button class="btn accent" data-testid="review-selected" type="button" @click="actReview(true)">审核通过（按所选组/版本资格）</button>
        </div>

        <div v-if="profile.snapshots.length" class="snapshot-list">
          <h4>已批准原图的不可变坐标快照</h4>
          <div v-for="s in profile.snapshots" :key="s.review_id" class="snapshot-card" data-testid="snapshot-card">
            <div><strong>{{ s.review_id }}</strong> · {{ s.reviewer }} · {{ s.approved_at }} · 组 {{ s.group_no }}（{{ s.version_label }}）</div>
            <div>实际距离：<strong>{{ s.distance_m }} 米</strong>；坐标：
              <span v-for="c in s.coords" :key="c.point_code" class="coord-chip">{{ c.point_code }}=({{ c.x }},{{ c.y }})</span>
            </div>
            <div v-if="s.recovered" class="ok-text">已凭原接件找回完整同组（来源：{{ s.recovery_source }}）</div>
          </div>
        </div>
      </div>

      <div v-if="actionResponse" class="result-box" :class="actionResponse.ok ? 'result-ok' : 'result-err'"
           data-testid="action-response">
        <strong>{{ actionResponse.ok ? '✔' : '✘' }} {{ actionResponse.message }}</strong>
        <pre v-if="responseDetails" class="response-json">{{ responseDetails }}</pre>
      </div>
    </div>

    <footer class="page-foot">
      <span>成组复测工作流 · 后端 /api/survey-batches、/api/endpoint-groups、/api/profile-sections</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { groupSurveyApi } from '@/api/groupSurvey'

type AnyRow = Record<string, any>

const busy = ref(false)
const errorMessage = ref('')
const notice = ref('')
const noticeOk = ref(true)

const batches = ref<AnyRow[]>([])
const receipts = ref<AnyRow[]>([])
const groups = ref<AnyRow[]>([])
const snapshotCount = ref(0)

const expandedBatches = ref<string[]>([])
const receiptsByBatch = reactive<Record<string, AnyRow[]>>({})
const groupNoDraft = reactive<Record<string, string>>({})
const supplementDraft = reactive<Record<string, string>>({})

const batchForm = reactive({
  project: 'P1P2剖面复测项目',
  submitter: '测绘员甲',
  batch_no: '',
  points: [
    { code: 'P1', x: '1', y: '0' },
    { code: 'P2', x: '29', y: '0' },
    { code: 'P3', x: '12', y: '' },
  ] as { code: string; x: string; y: string }[],
})
const lastBatchResult = ref<AnyRow | null>(null)

const groupForm = reactive({
  group_no: '',
  project: 'P1P2剖面复测项目',
  kind: 'original_intake',
  version_label: '25米旧组',
  profile_ref: '',
  endpoints: [
    { code: 'P1', x: '0', y: '0', delivered: true },
    { code: 'P2', x: '25', y: '0', delivered: true },
  ],
})

const profileRef = ref('')
const profile = ref<AnyRow | null>(null)
const selectedGroupNo = ref('')
const drawingInput = ref('')
const actionResponse = ref<AnyRow | null>(null)

function setNotice(text: string, ok = true) {
  notice.value = text
  noticeOk.value = ok
}

function kindLabel(kind: string) {
  return { original_intake: '原接件', revision: '改组新套组', manual: '手工登记', inline: '内联组' }[kind] || kind
}

async function reloadAll() {
  errorMessage.value = ''
  try {
    const [b, g] = await Promise.all([
      groupSurveyApi.listBatches(),
      groupSurveyApi.listGroups(),
    ])
    batches.value = b.items || []
    groups.value = g.items || []
    const r = await groupSurveyApi.listReceipts()
    receipts.value = r.items || []
    snapshotCount.value = groups.value.reduce((n, g) => n + (g.approvals?.length || 0), 0)
    for (const no of expandedBatches.value) await loadBatchReceipts(no)
  } catch (e) {
    errorMessage.value = e instanceof Error ? e.message : '列表加载失败'
  }
}

async function loadBatchReceipts(batchNo: string) {
  const detail = await groupSurveyApi.getBatch(batchNo)
  receiptsByBatch[batchNo] = detail.receipts || []
}

async function toggleBatch(no: string) {
  if (expandedBatches.value.includes(no)) {
    expandedBatches.value = expandedBatches.value.filter((x) => x !== no)
  } else {
    expandedBatches.value.push(no)
    await loadBatchReceipts(no)
  }
}

function fillExample() {
  batchForm.points = [
    { code: 'P1', x: '1', y: '0' },
    { code: 'P2', x: '29', y: '0' },
    { code: 'P3', x: '12', y: '' },
  ]
  if (!batchForm.project) batchForm.project = 'P1P2剖面复测项目'
}

async function submitBatch() {
  busy.value = true
  errorMessage.value = ''
  try {
    const body = {
      project: batchForm.project,
      submitter: batchForm.submitter,
      ...(batchForm.batch_no ? { batch_no: batchForm.batch_no } : {}),
      points: batchForm.points
        .filter((p) => p.code.trim())
        .map((p) => ({ point_code: p.code.trim(), 坐标X: p.x, 坐标Y: p.y })),
    }
    const res = await groupSurveyApi.submitBatch(body)
    lastBatchResult.value = res
    setNotice(res.message || '批次已提交', res.ok !== false)
    if (res.batch?.batch_no) {
      if (!expandedBatches.value.includes(res.batch.batch_no)) expandedBatches.value.push(res.batch.batch_no)
      await loadBatchReceipts(res.batch.batch_no)
    }
    await reloadAll()
  } catch (e) {
    errorMessage.value = e instanceof Error ? e.message : '批量提交失败'
  } finally {
    busy.value = false
  }
}

async function resubmit(batchNo: string, code: string) {
  const keyX = `${batchNo}:${code}:x`
  const keyY = `${batchNo}:${code}:y`
  const body = {
    point_code: code,
    坐标X: supplementDraft[keyX] ?? '',
    坐标Y: supplementDraft[keyY] ?? '',
    idempotency_key: `ui-${batchNo}-${code}-${Math.round(Number(supplementDraft[keyX]) * 1000 + Number(supplementDraft[keyY]) * 1000)}`,
  }
  const res = await groupSurveyApi.resubmitPoint(batchNo, body)
  setNotice(`${code} 补测：${res.message}（${res.code}）`, res.ok !== false)
  await loadBatchReceipts(batchNo)
  await reloadAll()
}

async function approveGroup(b: AnyRow) {
  const draft = groupNoDraft[b.batch_no]?.trim()
  const groupNo = draft || `EG-NEW-${String(b.batch_no).replace(/[^A-Za-z0-9]+/g, '-').slice(-12)}`
  const res = await groupSurveyApi.approveBatchGroup(b.batch_no, { group_no: groupNo })
  setNotice(`改组核定：${res.message}`, res.ok !== false)
  if (res.ok) await groupSurveyApi.verifyGroup(groupNo).catch(() => null)
  await reloadAll()
}

async function registerGroup() {
  const body: AnyRow = {
    project: groupForm.project,
    kind: groupForm.kind,
    version_label: groupForm.version_label,
    endpoints: groupForm.endpoints
      .filter((p) => p.code.trim())
      .map((p) => ({ point_code: p.code.trim(), x: p.x, y: p.y, delivered: p.delivered })),
  }
  if (groupForm.group_no.trim()) body.group_no = groupForm.group_no.trim()
  if (groupForm.profile_ref.trim()) body.profile_ref = groupForm.profile_ref.trim()
  const res = await groupSurveyApi.registerGroup(body)
  setNotice(`${res.code}：${res.message}`, res.ok !== false)
  await reloadAll()
}

async function verifyGroup(no: string) {
  const res = await groupSurveyApi.verifyGroup(no)
  setNotice(res.message, res.ok !== false)
  await reloadAll()
}

async function deliverGroup(no: string) {
  const res = await groupSurveyApi.deliverGroup(no)
  setNotice(res.message, res.ok !== false)
  await reloadAll()
}

async function loadProfile(ref?: string | number) {
  const target = String(ref ?? profileRef.value ?? '').trim()
  if (!target) {
    errorMessage.value = '请输入剖面 ID 或剖面编号'
    return
  }
  profileRef.value = target
  const res = await groupSurveyApi.profileDetail(target)
  if (res.ok === false) {
    actionResponse.value = res
    profile.value = null
    return
  }
  profile.value = res.profile
  selectedGroupNo.value = res.profile?.linked_group_no || ''
  drawingInput.value = res.profile?.drawing_distance_m != null ? String(res.profile.drawing_distance_m) : ''
}

function showAction(res: AnyRow) {
  actionResponse.value = res
  if (res?.profile) profile.value = res.profile
}

const responseDetails = computed(() => {
  const res = actionResponse.value
  if (!res) return ''
  const keep: AnyRow = {}
  for (const key of ['code', 'message', 'missing_points', 'missing_same_group', 'would_be_distance_m',
    'drawing_distance_m', 'group_distance_m', 'group_no', 'recovered', 'recovery_source', 'review', 'recheck']) {
    if (res[key] !== undefined) keep[key] = res[key]
  }
  return JSON.stringify(keep, null, 2)
})

async function actLink() {
  if (!profile.value || !selectedGroupNo.value) return
  showAction(await groupSurveyApi.linkGroup(profile.value.profile_id, selectedGroupNo.value))
  await loadProfile(profile.value.profile_id)
  await reloadAll()
}

async function actAdopt() {
  if (!profile.value || !selectedGroupNo.value) return
  showAction(await groupSurveyApi.adoptVersion(profile.value.profile_id, selectedGroupNo.value))
  await loadProfile(profile.value.profile_id)
}

async function actConfirm(code: string) {
  if (!profile.value) return
  showAction(await groupSurveyApi.confirmEndpoint(profile.value.profile_id, code))
  await loadProfile(profile.value.profile_id)
}

async function actDrawing() {
  if (!profile.value) return
  const distance = Number(drawingInput.value)
  if (!Number.isFinite(distance)) {
    errorMessage.value = '请输入有效的图上距离数值'
    return
  }
  showAction(await groupSurveyApi.setDrawingDistance(profile.value.profile_id, distance))
  await loadProfile(profile.value.profile_id)
}

async function actRecheck() {
  if (!profile.value) return
  const res = await groupSurveyApi.recheckDistance(profile.value.profile_id, selectedGroupNo.value || undefined)
  showAction(res)
  await loadProfile(profile.value.profile_id)
  await reloadAll()
}

async function actSubmit() {
  if (!profile.value) return
  const body = selectedGroupNo.value ? { group_no: selectedGroupNo.value } : {}
  showAction(await groupSurveyApi.submitProfile(profile.value.profile_id, body))
  await loadProfile(profile.value.profile_id)
}

async function actReview(useSelected: boolean) {
  if (!profile.value) return
  const body: AnyRow = { reviewer: '审图员（界面）' }
  if (useSelected && selectedGroupNo.value) body.group_no = selectedGroupNo.value
  const res = await groupSurveyApi.reviewProfile(profile.value.profile_id, body)
  showAction(res)
  await loadProfile(profile.value.profile_id)
  await reloadAll()
}

/** 一键搭建叙事世界：25 米原接件 + 原剖面 + 新批次(P1/P2=28, P3 缺Y) + 改组核对。 */
async function runDemo() {
  busy.value = true
  errorMessage.value = ''
  const t = String(Date.now()).slice(-6)
  const project = `叙事演示-${t}`
  const profNo = `PROF-DEMO-${t}`
  const oldNo = `EG-OLD-DEMO-${t}`
  const newNo = `EG-NEW-DEMO-${t}`
  const batchNo = `B-DEMO-${t}`
  try {
    const created = await groupSurveyApi.createProfile({
      profile_no: profNo, project, endpoint_codes: ['P1', 'P2'], drawing_distance_m: 25,
      editor: '剖面编辑', status: '已提交',
    })
    const pid = created.profile?.profile_id
    await groupSurveyApi.registerGroup({
      group_no: oldNo, project, kind: 'original_intake', version_label: '25米旧组', profile_id: pid,
      endpoints: [
        { point_code: 'P1', x: 0, y: 0, delivered: true },
        { point_code: 'P2', x: 25, y: 0, delivered: true },
      ],
    })
    await groupSurveyApi.submitBatch({
      batch_no: batchNo, project, submitter: '测绘员甲',
      points: [
        { point_code: 'P1', 坐标X: 1, 坐标Y: 0 },
        { point_code: 'P2', 坐标X: 29, 坐标Y: 0 },
        { point_code: 'P3', 坐标X: 12 },
      ],
    })
    await groupSurveyApi.approveBatchGroup(batchNo, { group_no: newNo, version_label: '28米新组', based_on_group_no: oldNo })
    await groupSurveyApi.verifyGroup(newNo)
    batchForm.project = project
    groupForm.project = project
    await reloadAll()
    await loadProfile(pid)
    selectedGroupNo.value = oldNo
    setNotice(`叙事示例已就绪：原剖面 ${profNo}（id=${pid}）关联 ${oldNo}=25 米；新组 ${newNo}=28 米已核对；P3 缺坐标Y待补测。可在④区选择办理分支。`)
  } catch (e) {
    errorMessage.value = e instanceof Error ? e.message : '演示初始化失败'
  } finally {
    busy.value = false
  }
}

onMounted(reloadAll)
</script>

<style scoped>
.panel {
  background: #fff;
  border: 1px solid var(--border-color, #d8dee6);
  border-radius: 10px;
  padding: 14px 16px;
  margin: 14px 0;
}
.panel h3 { margin: 0 0 10px; font-size: 15px; }
.panel h4 { margin: 14px 0 8px; font-size: 13px; color: #334155; }
.notice { padding: 8px 12px; border-radius: 8px; font-size: 13px; margin: 8px 0; }
.notice-ok { background: #ecfdf3; color: #166534; border: 1px solid #bbf7d0; }
.notice-err { background: #fef2f2; color: #b42318; border: 1px solid #fecaca; }
.muted { color: var(--muted, #64748b); }
.small { font-size: 11px; }
.error-text { color: #b42318; }
.ok-text { color: #166534; font-weight: 600; }
.point-editor { display: flex; flex-direction: column; gap: 6px; margin: 8px 0; }
.point-row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.point-row input { width: 130px; padding: 6px 8px; border: 1px solid var(--border-color, #d8dee6); border-radius: 6px; font-size: 13px; }
.point-row .code-input { width: 90px; font-weight: 600; }
.check-line { display: flex; align-items: center; gap: 4px; font-size: 12px; color: var(--muted, #64748b); }
.mini-input { width: 110px; padding: 4px 6px; border: 1px solid var(--border-color, #d8dee6); border-radius: 6px; font-size: 12px; margin: 2px 0; }
.btn.tiny { padding: 3px 8px; font-size: 12px; }
.badge { padding: 1px 8px; border-radius: 10px; font-size: 11px; font-weight: 600; display: inline-block; }
.badge-ok { background: #dcfce7; color: #166534; }
.badge-warn { background: #fef3c7; color: #92400e; }
.result-box { margin-top: 10px; padding: 10px 12px; border-radius: 8px; background: #f8fafc; border: 1px solid var(--border-color, #e2e8f0); font-size: 13px; }
.result-ok { background: #f0fdf4; border-color: #bbf7d0; }
.result-err { background: #fef2f2; border-color: #fecaca; }
.mini-table { margin-top: 8px; }
.receipt-block { margin-top: 10px; padding: 10px; background: #f8fafc; border: 1px dashed var(--border-color, #cbd5e1); border-radius: 8px; }
.coord-chip { display: inline-block; margin: 1px 4px 1px 0; padding: 1px 7px; background: #eef2ff; color: #3730a3; border-radius: 10px; font-size: 11px; }
.coord-missing { background: #fee2e2; color: #991b1b; }
.confirm-chip { margin: 0 4px; }
.profile-detail { margin-top: 10px; }
.detail-grid2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 18px; }
.detail-grid2 label { display: block; font-size: 11px; color: var(--muted, #64748b); }
.detail-grid2 span { font-size: 13px; }
.action-grid { display: flex; gap: 16px; flex-wrap: wrap; margin: 12px 0 8px; }
.action-grid label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted, #64748b); }
.action-grid select, .action-grid input { padding: 6px 10px; border: 1px solid var(--border-color, #d8dee6); border-radius: 6px; font-size: 13px; min-width: 220px; }
.button-row { display: flex; gap: 8px; flex-wrap: wrap; margin: 8px 0; }
.response-json { max-height: 260px; overflow: auto; background: #1e293b; color: #e2e8f0; border-radius: 6px; padding: 10px; font-size: 12px; margin: 8px 0 0; }
.snapshot-list { margin-top: 12px; }
.snapshot-card { border: 1px solid #bbf7d0; background: #f0fdf4; border-radius: 8px; padding: 8px 12px; margin-bottom: 8px; font-size: 13px; }
</style>
