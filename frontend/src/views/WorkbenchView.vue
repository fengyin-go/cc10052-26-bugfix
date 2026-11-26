<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <div v-if="notice" class="notice-panel" :class="notice.ok ? 'notice-ok' : 'notice-error'" data-testid="action-notice">
      <div class="notice-head">
        <strong>{{ notice.ok ? '处理结果' : '操作未通过' }}</strong>
        <button class="link" type="button" aria-label="关闭提示" @click="notice = null">×</button>
      </div>
      <p>{{ notice.message }}</p>
      <ul v-if="(notice.data?.dependency_report?.explanations || []).length" class="notice-reasons" data-testid="notice-dependency-explanations">
        <li v-for="(text, index) in notice.data.dependency_report.explanations" :key="index">{{ text }}</li>
      </ul>
      <div v-if="notice.data?.data_access" class="data-access" data-testid="data-access">
        <span>允许使用：{{ (notice.data.data_access.used_events || []).join('、') || '无' }}</span>
        <span>拒绝使用：{{ (notice.data.data_access.denied_events || []).join('、') || '无' }}</span>
      </div>
    </div>

    <section
      v-if="activeReceipt"
      ref="receiptPanel"
      class="gov-panel"
      data-testid="impact-receipt-panel"
      :data-receipt-id="receiptId(activeReceipt)"
    >
      <header class="gov-head">
        <div>
          <h3>口径影响回执 <span data-testid="receipt-id">{{ receiptId(activeReceipt) }}</span></h3>
          <p>{{ activeReceipt.message || activeReceipt.回执类型 || '提交后可在指标口径中心凭此编号追查' }}</p>
          <p class="muted">事件：{{ activeReceipt.event_code }}　下线时间：{{ activeReceipt.offline_at || '待提交' }}</p>
        </div>
        <div class="page-actions">
          <button v-if="meta.key === 'event_stream'" class="btn" type="button" @click="openCatalogReceipt(receiptId(activeReceipt))">
            到指标口径中心追查
          </button>
          <button class="btn ghost" type="button" @click="activeReceipt = null">关闭</button>
        </div>
      </header>

      <div v-if="receiptDiff(activeReceipt)?.stale" class="diff-box" data-testid="impact-diff">
        <strong>页面旧清单与提交结果存在差异（可追查）</strong>
        <ul>
          <li v-for="item in receiptDiff(activeReceipt).only_in_previous || []" :key="`old-${item.metric_code || item.identity}`" data-testid="diff-removed">
            旧清单有、提交结果无：{{ item.metric_code || item.identity }}；{{ item.reason_text }}
          </li>
          <li v-for="item in receiptDiff(activeReceipt).only_in_submission || []" :key="`new-${item.metric_code || item.identity}`" data-testid="diff-added">
            提交结果新增：{{ item.metric_code || item.identity }}；{{ item.reason_text }}
          </li>
          <li v-for="item in receiptDiff(activeReceipt).changed || []" :key="`changed-${item.metric_code || item.identity}`" data-testid="diff-changed">
            公式已变化：{{ item.metric_code || item.identity }}（{{ item.old_fingerprint }} → {{ item.new_fingerprint }}）
          </li>
        </ul>
      </div>

      <div class="impact-list">
        <article
          v-for="item in activeReceipt.items || activeReceipt.affected_metrics || []"
          :key="item.relation_id || item.metric_code"
          class="impact-item"
          :data-testid="`impact-item-${item.metric_code}`"
        >
          <header>
            <strong>{{ item.metric_code }}</strong>
            <span>{{ item.metric_name }}</span>
            <span class="tag">{{ item.metric_version }}</span>
            <span class="tag" :data-status="item.metric_status || item.status">{{ item.metric_status || item.status }}</span>
          </header>
          <p class="formula">{{ item.formula || item.计算口径 }}</p>
          <ul class="ref-list">
            <li v-for="(ref, index) in item.references || item.实际引用 || []" :key="`${item.metric_code}-ref-${index}`" data-testid="actual-reference">
              真实引用 <code>{{ ref.matched_text || ref.event_code }}</code>：
              <span :data-testid="`reference-location-${item.metric_code}`">{{ ref.location }}</span>
              <span v-if="ref.snippet" class="muted">（{{ ref.snippet }}）</span>
            </li>
          </ul>
          <p v-if="item.impact_status" class="muted">处理状态：{{ item.impact_status }}</p>

          <div v-for="trial in item.trials || []" :key="trial.trial_id" class="trial-box" data-testid="trial-request">
            <div>
              <strong data-testid="process-trial-label">处理试算出账请求：{{ trial.trial_id }}</strong>
              <span class="tag">{{ trial.billing_status || trial.status }}</span>
              <p class="muted">审批回执：{{ trial.approval_receipt_id || '—' }}；窗口截止：{{ trial.sample_cutoff || '—' }}</p>
              <p v-if="trial.decision_receipt_id" data-testid="trial-conclusion">
                结论回执：{{ trial.decision_receipt_id }}（{{ trial.decision === 'adopted' ? '正式采用' : trial.decision === 'terminated' ? '已终止' : trial.decision }}）
              </p>
            </div>
            <div v-if="!trial.decision" class="page-actions">
              <button
                class="btn primary"
                type="button"
                :data-testid="`trial-adopt-${trial.trial_id}`"
                @click="settleTrial(trial, 'adopt')"
              >
                正式采用
              </button>
              <button
                class="btn"
                type="button"
                :data-testid="`trial-terminate-${trial.trial_id}`"
                @click="settleTrial(trial, 'terminate')"
              >
                终止试算
              </button>
            </div>
            <button
              v-else-if="trial.confirmed_result_id"
              class="btn ghost"
              type="button"
              :data-testid="`reproduce-${trial.confirmed_result_id}`"
              @click="reproduceResult(trial.confirmed_result_id)"
            >
              复现确认结果
            </button>
          </div>

          <button
            v-if="item.metric_id"
            class="link"
            type="button"
            :data-testid="`impact-check-${item.metric_code}`"
            @click="openMetricDetail(Number(item.metric_id))"
          >
            核查口径可用性 / 处理公式
          </button>
        </article>
        <p v-if="!(activeReceipt.items || []).length" class="empty-state">没有公式完整引用该事件；同前缀或备注相同不会进入清单。</p>
      </div>
    </section>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="row in rows"
          :key="String(row.id)"
          :data-testid="`row-${row.id}`"
          :data-status="String(row.status)"
          :class="{ 'receipt-linked-row': isReceiptMetric(row) }"
        >
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>
            <div>{{ row.status }}</div>
            <span v-if="row.下线残留 === '是' || row.offline_residual === true" class="tag tag-danger" data-testid="offline-residual">下线残留</span>
            <div v-if="rowReceiptId(row)" class="receipt-link">
              <button
                class="link"
                type="button"
                :data-testid="`metric-row-receipt-${row.id}`"
                @click="openCatalogReceipt(rowReceiptId(row))"
              >
                回执 {{ rowReceiptId(row) }}
              </button>
            </div>
            <div v-if="rowDependencyLocations(row).length" class="muted" data-testid="row-dependency-location">
              真实依赖位置：{{ rowDependencyLocations(row).join('；') }}
            </div>
          </td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
            <button
              v-if="meta.key === 'event_stream'"
              class="link"
              type="button"
              :data-testid="`view-impact-${row.id}`"
              @click="openEventImpact(row)"
            >
              查看受影响指标
            </button>
            <button
              v-if="meta.key === 'metric_catalog'"
              class="link"
              type="button"
              :data-testid="`metric-detail-${row.id}`"
              @click="openMetricDetail(Number(row.id))"
            >
              指标明细
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" required />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <div v-if="offlineState" class="modal-backdrop" data-testid="offline-confirm-modal">
      <section class="modal modal-wide">
        <h3>下线确认：{{ offlineState.row.事件编码 }}</h3>
        <p class="muted">仅匹配计算口径中的完整事件引用；前缀相同、备注文字相同均不算依赖。</p>
        <p v-if="offlineState.loading">正在读取提交时影响清单…</p>
        <p v-else-if="offlineState.error" class="error-text">{{ offlineState.error }}</p>
        <template v-else-if="offlineState.preview">
          <p data-testid="preview-count">将影响 {{ offlineState.preview.items?.length || 0 }} 条指标口径</p>
          <div class="impact-list">
            <article
              v-for="item in offlineState.preview.items || []"
              :key="item.relation_id || item.metric_code"
              class="impact-item"
              :data-testid="`confirm-impact-${item.metric_code}`"
            >
              <header><strong>{{ item.metric_code }}</strong><span>{{ item.计算口径 }}</span></header>
              <ul class="ref-list">
                <li v-for="(ref, index) in item.references || []" :key="index">
                  <code>{{ ref.matched_text }}</code> → {{ ref.location }}
                </li>
              </ul>
            </article>
            <p v-if="!(offlineState.preview.items || []).length" class="empty-state">没有真实公式引用，可安全下线。</p>
          </div>
        </template>
        <p v-if="offlineState.submitError" class="error-text">{{ offlineState.submitError }}</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="offlineState = null">取消</button>
          <button
            class="btn primary"
            type="button"
            data-testid="confirm-offline-submit"
            :disabled="offlineState.submitting || offlineState.loading"
            @click="confirmOffline"
          >
            {{ offlineState.submitting ? '提交中…' : '确认下线并生成回执' }}
          </button>
        </div>
      </section>
    </div>

    <div v-if="detailState" class="modal-backdrop" data-testid="metric-detail-modal">
      <section class="modal modal-wide">
        <header class="gov-head">
          <h3>指标明细与依赖核查</h3>
          <button class="link" type="button" @click="detailState = null">关闭</button>
        </header>
        <p v-if="detailState.loading">正在核查公式依赖…</p>
        <p v-else-if="detailState.error" class="error-text">{{ detailState.error }}</p>
        <template v-else-if="detailState.data">
          <dl class="detail-grid">
            <dt>指标编码</dt><dd>{{ detailState.data.entry?.指标编码 || detailState.data.metric_code }}</dd>
            <dt>计算口径</dt><dd data-testid="detail-formula">{{ detailReport?.formula }}</dd>
            <dt>口径版本</dt><dd>{{ detailState.data.entry?.口径版本 }}</dd>
            <dt>状态</dt><dd>{{ detailState.data.entry?.status }}</dd>
          </dl>

          <div v-if="detailReport?.blocked" class="diff-box" data-testid="detail-dependency-blocked">
            <strong>公式在以下位置真实依赖下线事件</strong>
            <ul>
              <li v-for="(text, index) in detailReport.explanations || []" :key="index" data-testid="dependency-explanation">{{ text }}</li>
            </ul>
          </div>
          <div v-else class="notice-panel notice-ok" data-testid="detail-dependency-clear">
            未发现已下线事件的完整公式引用，可用于生效和新计算。
          </div>

          <p v-if="detailState.data.receipt_id || detailState.data.entry?.impact_receipt_id">
            影响回执：
            <button class="link" type="button" data-testid="detail-receipt-link" @click="openCatalogReceipt(String(detailState.data.receipt_id || detailState.data.entry?.impact_receipt_id))">
              {{ detailState.data.receipt_id || detailState.data.entry?.impact_receipt_id }}
            </button>
          </p>

          <div v-for="trial in detailState.data.trials || []" :key="trial.trial_id" class="trial-box">
            <strong>处理试算出账请求：{{ trial.trial_id }}</strong>
            <span class="tag">{{ trial.billing_status || trial.status }}</span>
            <p class="muted">审批回执：{{ trial.approval_receipt_id }}</p>
            <div v-if="!trial.decision" class="page-actions">
              <button class="btn primary" type="button" @click="settleTrial(trial, 'adopt', Number(detailState.data.entry?.id))">正式采用</button>
              <button class="btn" type="button" @click="settleTrial(trial, 'terminate', Number(detailState.data.entry?.id))">终止试算</button>
            </div>
            <p v-else data-testid="trial-conclusion">{{ trial.decision_receipt_id }} / {{ trial.decision }}</p>
          </div>

          <div v-for="item in detailState.data.historical_results || []" :key="item.result_id" class="trial-box">
            <strong>历史结果 {{ item.result_id }}</strong>
            <button class="btn ghost" type="button" @click="reproduceResult(String(item.result_id))">按快照复现</button>
          </div>

          <section class="trial-form">
            <h4>补登下线前试算审批回执</h4>
            <label><span>审批回执编号</span><input v-model="trialForm.approval" data-testid="trial-approval-input" placeholder="APR-..." /></label>
            <label><span>样本数</span><input v-model="trialForm.sampleCount" inputmode="numeric" /></label>
            <label><span>试算值</span><input v-model="trialForm.resultValue" inputmode="decimal" /></label>
            <button class="btn" type="button" data-testid="trial-qualify-submit" @click="qualifyTrial(Number(detailState.data.entry?.id))">登记试算资格</button>
          </section>

          <p v-if="detailActionError" class="error-text" data-testid="new-job-blocked">{{ detailActionError }}</p>
          <div class="page-actions">
            <button class="btn primary" type="button" data-testid="new-job-same-formula" @click="launchNewJob(Number(detailState.data.entry?.id))">
              用同一公式发起全新作业
            </button>
            <button class="btn" type="button" @click="openMetricDetail(Number(detailState.data.entry?.id))">重新核查</button>
            <button
              v-if="detailState.data.can_restore"
              class="btn primary"
              type="button"
              data-testid="restore-usable"
              @click="restoreMetric(Number(detailState.data.entry?.id))"
            >
              核查通过并恢复可用
            </button>
          </div>
        </template>
      </section>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import {
  createEntry,
  downloadEntries,
  getDomainJson,
  listEntries,
  moduleMeta,
  postDomainJson,
  runAction as applyAction,
} from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const route = useRoute()
const router = useRouter()
const meta = computed(() => moduleMeta(props.moduleKey))
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = computed(() => meta.value.fields.slice(0, 3))
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const activeReceipt = ref<any>(null)
const receiptPanel = ref<HTMLElement | null>(null)
const notice = ref<{ ok: boolean; message: string; data?: any } | null>(null)
const offlineState = ref<{
  row: EntryRow
  preview: any
  loading: boolean
  error: string
  submitError: string
  submitting: boolean
} | null>(null)
const detailState = ref<{ loading: boolean; error: string; data: any } | null>(null)
const detailActionError = ref('')
const trialForm = reactive({ approval: '', sampleCount: '', resultValue: '' })

const stats = computed(() => [
  { label: meta.value.metrics[0], value: total.value },
  { label: meta.value.metrics[1], value: rows.value.filter((row) => row.status === meta.value.statuses[1]).length },
  {
    label: meta.value.metrics[2],
    value: rows.value.filter((row) => row.status === meta.value.statuses[meta.value.statuses.length - 1]).length,
  },
])
const statusSummary = computed(() =>
  meta.value.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)
const detailReport = computed(() => detailState.value?.data?.dependency_report || null)

function receiptId(receipt: any): string {
  return String(receipt?.receipt_id || receipt?.id || receipt?.回执编号 || '')
}

function receiptDiff(receipt: any): any {
  return receipt?.diff || receipt?.差异 || null
}

function rowReceiptId(row: EntryRow): string {
  return String(
    (row as any).impact_receipt_id
    || (row as any).下线影响回执
    || (row as any).offline_receipt_id
    || '',
  )
}

function rowDependencyLocations(row: EntryRow): string[] {
  const locations = (row as any).公式依赖位置
  return Array.isArray(locations) ? locations.map(String) : []
}

function isReceiptMetric(row: EntryRow): boolean {
  if (!activeReceipt.value) return false
  const codes: string[] = activeReceipt.value.metric_codes
    || (activeReceipt.value.items || []).map((item: any) => item.metric_code)
  return codes.includes(String(row.指标编码 || ''))
}

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.value.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.value.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.value.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  notice.value = null
  if (meta.value.key === 'event_stream' && action === '下线事件') {
    await openOfflineModal(row)
    return
  }
  try {
    const result = await applyAction(meta.value.key, Number(row.id), action)
    notice.value = { ok: result.ok, message: result.message, data: result }
    if (result.receipt) {
      activeReceipt.value = result.receipt
      await nextTick()
      receiptPanel.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
    if (!result.ok) errorMessage.value = result.message
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

async function openOfflineModal(row: EntryRow) {
  offlineState.value = { row, preview: null, loading: true, error: '', submitError: '', submitting: false }
  try {
    const preview = await getDomainJson<any>(`/api/event_stream/${Number(row.id)}/offline-preview`)
    if (offlineState.value) {
      offlineState.value.preview = preview
      offlineState.value.loading = false
    }
  } catch (error) {
    if (offlineState.value) {
      offlineState.value.loading = false
      offlineState.value.error = error instanceof Error ? error.message : '下线清单读取失败'
    }
  }
}

async function confirmOffline() {
  if (!offlineState.value?.preview) return
  offlineState.value.submitting = true
  offlineState.value.submitError = ''
  const { row, preview } = offlineState.value
  try {
    const pageItems = activeReceipt.value?.event_id === row.id
      ? (activeReceipt.value.items || activeReceipt.value.affected_metrics || [])
      : undefined
    const result = await applyAction('event_stream', Number(row.id), '下线事件', {
      preview_id: preview.preview_id,
      confirmation_id: preview.preview_id,
      page_items: pageItems,
    })
    if (!result.ok) throw new Error(result.message)
    activeReceipt.value = result.receipt || result.impact_receipt || result
    offlineState.value = null
    notice.value = { ok: true, message: result.message, data: result }
    await reload()
    await nextTick()
    receiptPanel.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (error) {
    if (offlineState.value) {
      offlineState.value.submitError = error instanceof Error ? error.message : '下线提交失败'
      offlineState.value.submitting = false
    }
  }
}

async function openEventImpact(row: EntryRow) {
  errorMessage.value = ''
  try {
    const receiptIdValue = row.offline_receipt_id || row.下线影响回执
    let data: any
    if (receiptIdValue) {
      data = await getDomainJson(`/api/receipts/${encodeURIComponent(String(receiptIdValue))}`)
    } else {
      data = await getDomainJson(`/api/event_stream/${Number(row.id)}/impact`)
    }
    activeReceipt.value = data.receipt || data.offline_confirmation || data
    await nextTick()
    receiptPanel.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '影响清单读取失败'
  }
}

async function openCatalogReceipt(id: string) {
  if (!id) return
  if (meta.value.key !== 'metric_catalog') {
    await router.push({ path: '/metric_catalog', query: { receipt_id: id } })
    return
  }
  try {
    activeReceipt.value = await getDomainJson(`/api/receipts/${encodeURIComponent(id)}`)
    await nextTick()
    receiptPanel.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '回执读取失败'
  }
}

async function openMetricDetail(id: number) {
  detailActionError.value = ''
  detailState.value = { loading: true, error: '', data: null }
  try {
    detailState.value.data = await getDomainJson<any>(`/api/metric_catalog/${id}/dependency-check`)
    detailState.value.loading = false
  } catch (error) {
    detailState.value.loading = false
    detailState.value.error = error instanceof Error ? error.message : '指标明细读取失败'
  }
}

async function restoreMetric(id: number) {
  try {
    const result = await applyAction('metric_catalog', id, '确认仍可用')
    notice.value = { ok: result.ok, message: result.message, data: result }
    if (!result.ok) {
      detailState.value = { loading: false, error: result.message, data: result }
    } else {
      await openMetricDetail(id)
    }
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '恢复操作失败'
  }
}

async function settleTrial(trial: any, decision: 'adopt' | 'terminate', metricId?: number) {
  try {
    let result: any
    if (metricId) {
      const action = decision === 'adopt' ? '正式采用试算' : '终止试算'
      result = await applyAction('metric_catalog', metricId, action, { trial_id: trial.trial_id, decision })
    } else {
      result = await postDomainJson('/api/trials/settle', { trial_id: trial.trial_id, decision })
    }
    if (!result.ok) throw new Error(result.message)
    Object.assign(trial, result.trial || {})
    notice.value = { ok: true, message: result.message, data: result }
    if (activeReceipt.value && receiptId(activeReceipt.value)) {
      const refreshed = await getDomainJson<any>(`/api/receipts/${receiptId(activeReceipt.value)}`)
      activeReceipt.value = refreshed
    }
    if (detailState.value?.data?.entry?.id) {
      await openMetricDetail(Number(detailState.value.data.entry.id))
    }
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '试算结论处理失败'
  }
}

async function launchNewJob(metricId: number) {
  const entry = detailState.value?.data?.entry
  if (!entry) return
  try {
    const created: any = await createEntry('metric_compute', {
      作业名称: `${entry.指标编码}全新作业`,
      指标编码: String(entry.指标编码 || ''),
      metric_id: metricId,
      计算窗口: String(entry.聚合窗口 || '日窗口'),
      formula_snapshot: String(entry.计算口径 || ''),
      dependency_fingerprint: detailReport.value?.formula_fingerprint || '',
    })
    if (!created.ok) throw new Error(created.message)
    const jobId = Number(created.entry?.id)
    const result = await applyAction('metric_compute', jobId, '启动作业', {
      metric_id: metricId,
      formula: entry.计算口径,
      formula_fingerprint: detailReport.value?.formula_fingerprint,
    })
    notice.value = { ok: result.ok, message: `新作业 #${jobId}：${result.message}`, data: result }
    detailActionError.value = result.ok ? '' : result.message
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '全新作业发起失败'
  }
}

async function qualifyTrial(metricId: number) {
  try {
    const values = {
      metric_id: metricId,
      approval_receipt_id: trialForm.approval,
      sample_count: Number(trialForm.sampleCount || 0),
      result_value: trialForm.resultValue === '' ? undefined : Number(trialForm.resultValue),
    }
    const result = await postDomainJson('/api/trials/qualify', { values })
    notice.value = { ok: true, message: String(result.message || '试算资格已登记'), data: result }
    trialForm.approval = ''
    trialForm.sampleCount = ''
    trialForm.resultValue = ''
    await openMetricDetail(metricId)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '试算资格登记失败'
  }
}

async function reproduceResult(resultId: string) {
  try {
    const result = await getDomainJson<any>(`/api/metric-results/${encodeURIComponent(resultId)}/reproduce`)
    notice.value = {
      ok: true,
      message: `已按确认时快照复现 ${result.metric_code}，结果=${result.value}。${result.message}`,
      data: result,
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '历史结果复现失败'
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.value.key, filters.value)
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(async () => {
  await reload()
  const receiptFromQuery = route.query.receipt_id
  if (receiptFromQuery) await openCatalogReceipt(String(receiptFromQuery))
})
</script>

<style scoped>
.notice-panel,
.gov-panel {
  border: 1px solid #d0d7de;
  border-radius: 10px;
  padding: 14px 16px;
  margin: 12px 0;
  background: #f8fafc;
}
.notice-ok { border-color: #1a7f37; background: #ecfdf3; }
.notice-error { border-color: #d92d20; background: #fef3f2; }
.notice-head,
.gov-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }
.notice-reasons { margin: 8px 0 0; padding-left: 18px; }
.gov-head h3 { margin: 0 0 6px; }
.muted { color: #667085; font-size: 13px; }
.diff-box { border-left: 4px solid #f79009; background: #fffaeb; padding: 10px 12px; border-radius: 6px; margin: 10px 0; }
.impact-list { display: grid; gap: 10px; margin-top: 10px; }
.impact-item,
.trial-box { border: 1px solid #e4e7ec; border-radius: 8px; padding: 10px 12px; background: #fff; }
.impact-item header { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.formula,
.ref-list code,
code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.ref-list { margin: 8px 0; padding-left: 18px; }
.tag { display: inline-flex; align-items: center; border-radius: 999px; padding: 1px 8px; font-size: 12px; background: #eef2f6; }
.tag-danger { background: #fee4e2; color: #b42318; }
.trial-box { margin-top: 8px; background: #fcfcfd; }
.modal-wide { width: min(860px, 100%); }
.detail-grid { display: grid; grid-template-columns: 110px 1fr; gap: 8px 12px; }
.detail-grid dt { color: #667085; }
.detail-grid dd { margin: 0; }
.trial-form { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)) auto; gap: 8px; align-items: end; margin-top: 14px; }
.trial-form label { display: grid; gap: 4px; font-size: 12px; }
.data-access { display: flex; gap: 16px; margin-top: 8px; font-size: 13px; }
.receipt-linked-row { outline: 2px solid #93c5fd; outline-offset: -2px; }
@media (max-width: 760px) {
  .trial-form { grid-template-columns: 1fr; }
  .detail-grid { grid-template-columns: 1fr; }
}
</style>
