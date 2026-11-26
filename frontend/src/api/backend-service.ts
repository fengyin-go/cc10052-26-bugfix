import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
}

export async function createEntry(
  key: string,
  values: Record<string, unknown>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
  payload: Record<string, unknown> = {},
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action, ...payload }),
  })
  return await response.json()
}

export async function getDomainJson<T = Record<string, unknown>>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error('治理信息读取失败')
  return (await response.json()) as T
}

export async function postDomainJson<T = Record<string, unknown>>(
  path: string,
  payload: Record<string, unknown> = {},
): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(payload) })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) {
    let detail = '治理操作失败'
    if (data && typeof data === 'object' && 'detail' in data) {
      const raw = (data as { detail: unknown }).detail
      detail = typeof raw === 'string' ? raw : JSON.stringify(raw)
    }
    throw new Error(detail)
  }
  return data as T
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}
