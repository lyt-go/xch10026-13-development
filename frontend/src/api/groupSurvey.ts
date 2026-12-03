/** 成组复测工作流 API：批次回执、端点组、剖面版本资格与审核。 */
import { request } from './client'

export type Json = Record<string, any>

async function readJson<T = Json>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const data = (await response.json().catch(() => ({}))) as T
  return data
}

function buildQuery(params: Record<string, string | number | undefined | null>): string {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') query.set(key, String(value))
  }
  const text = query.toString()
  return text ? `?${text}` : ''
}

export const groupSurveyApi = {
  // 批次与逐点回执
  submitBatch(body: Json, idempotencyKey?: string) {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey
    return readJson<Json>('/api/survey-batches', {
      method: 'POST', headers, body: JSON.stringify(body),
    })
  },
  listBatches(params: Record<string, string> = {}) {
    return readJson<{ ok: boolean; items: Json[]; total: number }>(`/api/survey-batches${buildQuery(params)}`)
  },
  getBatch(batchNo: string) {
    return readJson<Json>(`/api/survey-batches/${encodeURIComponent(batchNo)}`)
  },
  resubmitPoint(batchNo: string, body: Json, idempotencyKey?: string) {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey
    return readJson<Json>(
      `/api/survey-batches/${encodeURIComponent(batchNo)}/resubmit`,
      { method: 'POST', headers, body: JSON.stringify(body) },
    )
  },
  approveBatchGroup(batchNo: string, body: Json = {}) {
    return readJson<Json>(
      `/api/survey-batches/${encodeURIComponent(batchNo)}/approve-group`,
      { method: 'POST', body: JSON.stringify(body) },
    )
  },
  listReceipts(params: Record<string, string> = {}) {
    return readJson<{ ok: boolean; items: Json[]; total: number }>(`/api/survey-receipts${buildQuery(params)}`)
  },
  // 端点组
  registerGroup(body: Json) {
    return readJson<Json>('/api/endpoint-groups', { method: 'POST', body: JSON.stringify(body) })
  },
  listGroups(project?: string) {
    return readJson<{ ok: boolean; items: Json[]; total: number }>(
      `/api/endpoint-groups${buildQuery({ project })}`,
    )
  },
  verifyGroup(groupNo: string) {
    return readJson<Json>(`/api/endpoint-groups/${encodeURIComponent(groupNo)}/verify`, {
      method: 'POST', body: JSON.stringify({}),
    })
  },
  deliverGroup(groupNo: string) {
    return readJson<Json>(`/api/endpoint-groups/${encodeURIComponent(groupNo)}/deliver`, {
      method: 'POST', body: JSON.stringify({}),
    })
  },
  // 剖面版本资格
  createProfile(body: Json) {
    return readJson<Json>('/api/profile-sections', { method: 'POST', body: JSON.stringify(body) })
  },
  profileDetail(ref: string | number) {
    return readJson<Json>(`/api/profile-sections/${encodeURIComponent(String(ref))}`)
  },
  linkGroup(ref: string | number, groupNo: string) {
    return readJson<Json>(`/api/profile-sections/${encodeURIComponent(String(ref))}/link-group`, {
      method: 'POST', body: JSON.stringify({ group_no: groupNo }),
    })
  },
  adoptVersion(ref: string | number, groupNo: string) {
    return readJson<Json>(`/api/profile-sections/${encodeURIComponent(String(ref))}/adopt`, {
      method: 'POST', body: JSON.stringify({ group_no: groupNo }),
    })
  },
  confirmEndpoint(ref: string | number, pointCode: string) {
    return readJson<Json>(`/api/profile-sections/${encodeURIComponent(String(ref))}/confirm-endpoint`, {
      method: 'POST', body: JSON.stringify({ point_code: pointCode }),
    })
  },
  setDrawingDistance(ref: string | number, distance: number) {
    return readJson<Json>(`/api/profile-sections/${encodeURIComponent(String(ref))}/drawing-distance`, {
      method: 'POST', body: JSON.stringify({ distance_m: distance }),
    })
  },
  recheckDistance(ref: string | number, groupNo?: string) {
    return readJson<Json>(`/api/profile-sections/${encodeURIComponent(String(ref))}/recheck-distance`, {
      method: 'POST', body: JSON.stringify({ group_no: groupNo }),
    })
  },
  submitProfile(ref: string | number, body: Json = {}) {
    return readJson<Json>(`/api/profile-sections/${encodeURIComponent(String(ref))}/submit`, {
      method: 'POST', body: JSON.stringify(body),
    })
  },
  reviewProfile(ref: string | number, body: Json) {
    return readJson<Json>(`/api/profile-sections/${encodeURIComponent(String(ref))}/review`, {
      method: 'POST', body: JSON.stringify(body),
    })
  },
}
