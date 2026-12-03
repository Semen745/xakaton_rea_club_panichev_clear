import type {
  DemoAppointment,
  DemoPatient,
  DashboardOverview,
  DashboardPortfolio,
  Journey,
  JourneyOverview,
  ServiceTransition,
  EtlLogsResponse,
  DataQuality,
  RoiAudience,
  MessageDraft,
  PatientDetail,
  QueuePatient,
  QueueSort, Horizon, ModelMetrics,
  RoiResponse,
} from './types';
import type { AssistantReply, AssistantRequest } from '../components/assistantContext';
import type { CohortReport, VisitPeriod } from '../pages/roiModel';

const API_BASE = (import.meta.env.VITE_API_URL as string | undefined) || '/api';

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
    ...init,
  });
  if (!res.ok) {
    const detail = await res.text().catch(() => '');
    throw new Error(`API ${res.status}: ${detail || res.statusText}`);
  }
  return res.json() as Promise<T>;
}

function dashboardQuery(category?: string, period?: VisitPeriod) {
  const values = new URLSearchParams();
  if (category) values.set('category', category);
  if (period) {
    values.set('from', period.date_from);
    values.set('to', period.date_to);
  }
  return values.size ? '?' + values.toString() : '';
}

export const api = {
  askAssistant: (payload: AssistantRequest) =>
    request<AssistantReply>('/assistant/chat', {method:'POST', body:JSON.stringify(payload)}),

  getRoiCohorts: (period: VisitPeriod | null = null) => {
    const query = period ? '?' + new URLSearchParams({ ...period }).toString() : '';
    return request<CohortReport>('/roi/cohorts' + query);
  },
  getExecutive: (month: string) => request<ExecutiveReport>('/dashboard/executive' + (month ? '?month=' + encodeURIComponent(month) : '')),
  getOverview: (category?: string, period?: VisitPeriod) =>
    request<DashboardOverview>('/dashboard/overview' + dashboardQuery(category, period)),

  getPortfolio: (category?: string, period?: VisitPeriod) =>
    request<DashboardPortfolio>('/dashboard/portfolio' + dashboardQuery(category, period)),

  getModelMetrics: () => request<{data_source: 'real' | 'demo' | 'empty'; is_demo_mode: boolean; metrics: ModelMetrics | null}>('/dashboard/metrics'),

  getJourney: (journey: Journey) => request<JourneyOverview>(`/dashboard/journey?journey=${journey}`),

  getQueue: (params: {
    trigger?: string; segment?: string; min_risk?: number; limit?: number; offset?: number; sort?: QueueSort; horizon?: Horizon; search?: string;
    journey?: Journey; transition?: ServiceTransition; draftsOnly?: boolean;
  } = {}) => {
    const q = new URLSearchParams();
    if (params.draftsOnly) q.set('drafts_only', 'true');
    if (params.trigger) q.set('trigger', params.trigger);
    if (params.segment) q.set('segment', params.segment);
    if (params.search) q.set('search', params.search);
    if (params.journey) q.set('journey', params.journey);
    if (params.transition) {
      q.set('from_category', params.transition.antecedent);
      q.set('to_category', params.transition.consequent);
    }
    if (params.min_risk) q.set('min_risk', String(params.min_risk));
    if (params.limit) q.set('limit', String(params.limit));
    if (params.offset) q.set('offset', String(params.offset));
    if (params.horizon) q.set('horizon', String(params.horizon));
    if (params.sort) {
      q.set('sort_by', params.sort === 'risk_high' ? 'churn_prob' : params.sort);
      q.set('sort_dir', params.sort === 'last_visit' ? 'asc' : 'desc');
    }
    const qs = q.toString();
    return request<{ items: QueuePatient[]; has_more: boolean; cutoff: string | null }>(`/queue${qs ? `?${qs}` : ''}`);
  },

  getPatient: (id: number) => request<PatientDetail>(`/patients/${id}`),

  getDemoPatient: (id: number) => request<DemoPatient>(`/demo/patients/${id}`),

  requestDemoAppointment: (id: number) =>
    request<{ requested_at: string }>(`/demo/patients/${id}/appointments`, { method: 'POST' }),

  getDemoAppointments: () => request<{ items: DemoAppointment[] }>('/demo/appointments'),

  generateDraft: (id: number, tone?: string, force = false) =>
    request<MessageDraft>(`/patients/${id}/draft`, {
      method: 'POST',
      body: JSON.stringify({ tone: tone || null, force }),
    }),

  prepareManualDraft: (id: number, tone: string, sourceMessageId?: number) =>
    request<MessageDraft>(`/patients/${id}/draft`, {
      method: 'POST',
      body: JSON.stringify({ tone, manual: true, source_message_id: sourceMessageId }),
    }),

  patchMessage: (msgId: number, payload: { body_text?: string; status?: 'DRAFT' | 'APPROVED' | 'SENT' }) =>
    request<MessageDraft>(`/messages/${msgId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  uploadCards: (file: File | File[], onProgress: (percent: number) => void) =>
    new Promise<{ new_visits: number; elapsed_seconds: number; recalculated_mart: boolean; statuses: Record<string, number>; identity_review: number; skipped_files: number; import_batch_id: number }>((resolve, reject) => {
      const form = new FormData();
      if (Array.isArray(file)) {
        for (const card of file) {
          const path = card.webkitRelativePath.split('/').slice(1).join('/') || card.name;
          const supported = /\.(xlsx?|html?)$/i.test(card.name) && !card.name.startsWith('~$');
          form.append('files', supported ? card : new Blob(), path);
        }
      } else form.append('file', file);
      const xhr = new XMLHttpRequest();
      xhr.open('POST', `${API_BASE}/etl/${Array.isArray(file) ? 'upload-folder' : 'upload'}`);
      xhr.responseType = 'json';
      xhr.timeout = 120_000;
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) onProgress(Math.round(100 * event.loaded / event.total));
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300 && xhr.response) resolve(xhr.response);
        else reject(new Error(xhr.status === 413 ? 'Файл больше допустимого размера' : 'Проверьте формат и содержимое выгрузки'));
      };
      xhr.onerror = () => reject(new Error('Соединение с сервером прервалось'));
      xhr.ontimeout = () => reject(new Error('Сервер не ответил вовремя. Проверьте журнал загрузок'));
      xhr.send(form);
    }),

  getDataQuality: () => request<DataQuality>('/etl/quality'),

  getImportBatches: () => request<{items: ImportBatch[]}>('/etl/import-batches'),

  getImportErrors: (batchId: number) => request<{items: ImportErrorGroup[]}>(`/etl/import-batches/${batchId}/errors`),

  getEtlLogs: () => request<EtlLogsResponse>('/etl/logs'),

  simulateRoi: (payload: {
    conversion_pct: number;
    contact_cost_rub: number;
    avg_margin_pct: number;
    platform_monthly_cost_rub: number;
    trigger_filter?: string | null;
    audience?: RoiAudience;
  }) =>
    request<RoiResponse>('/roi/simulate', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
};

export const fmtRub = (v: number | null | undefined) =>
  v == null ? '—' : `${Math.round(v).toLocaleString('ru-RU')} ₽`;

export interface ImportBatch {
  batch_id: number; source: 'ui_upload' | 'inbox_watcher'; started_at: string;
  new_visits: number; duplicates: number; error_count: number;
  skipped_files: number; duration_sec: number;
}

export interface ImportErrorGroup {
  error_code: string; error_message: string; files: number; examples: string[];
}

export interface ExecutiveReport {
  demo: boolean; first: string | null; last: string | null; updated: string | null; drafts: number; errors: number;
  period: null | {
    start: string; end: string; previous_start: string; previous_end: string;
    current: [number, number]; previous: [number, number] | null;
    daily: Record<number, number>; prior_daily: Record<number, number> | null;
    categories: [string, number][]; doctors: [string, number][]; segments: [string, number][];
  };
}
