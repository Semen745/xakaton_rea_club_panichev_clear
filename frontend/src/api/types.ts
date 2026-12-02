export interface MonthlyPoint {
  month: string;
  revenue: number;
  paid_visits: number;
  empty_visits: number;
}

export type Journey = 'prosthetics' | 'implants' | 'orthodontics';
export interface ServiceTransition {
  antecedent: string;
  consequent: string;
}

interface StageMetrics {
  patients: number;
  lines: number;
  amount: number;
  avg_line: number | null;
}

export interface JourneyOverview {
  cutoff: string | null;
  count: number;
  min_days: number;
  max_days: number | null;
  potential: number | null;
  unit_value: number | null;
  steps: (StageMetrics & { title: string })[];
  support: StageMetrics;
}

export interface DashboardOverview {
  total_revenue: number;
  total_visits: number;
  paid_visits: number;
  empty_visits: number;
  empty_visits_pct: number;
  avg_paid_check: number | null;
  unique_patients: number;
  value_at_risk_rub: number;
  risk_share_pct: number;
  revenue_share_pct: number;
  service_count: number | null;
  mart_updated_at: string | null;
  forecast_as_of?: string | null;
  monthly_series: MonthlyPoint[];
}

export interface DashboardPortfolio {
  categories: { category: string; lines: number; amount: number; pct: number }[];
  subcategories: { category: string; subcategory: string; lines: number; amount: number; patients: number; avg_line: number }[];
  empty_reasons: { code: string; cards: number }[];
  segments_rfm: { segment: string; patients: number; revenue: number; value_at_risk: number; annual_revenue: number }[];
  doctors_top: { doctor_code: string; lines: number; amount: number; patients: number }[];
  top_associations: (ServiceTransition & {
    pair_patients: number;
    potential_rub: number | null;
    eligible_patients: number;
    target_avg_check: number | null;
    support: number;
    confidence: number;
    lift: number;
  })[];
  ml_metrics?: ModelMetrics | null;
  is_demo_mode: boolean;
}

export type Horizon = 30 | 90 | 180;
export interface ModelMetrics {
  trained_at?: string;
  quality_by_horizon: Record<Horizon, { roc_auc: number | null; brier: number | null; ece: number | null }>;
}

export interface QueuePatient {
  churn_prob: number | null;
  churn_horizon_days: Horizon;
  channels?: string[];
  patient_id: number;
  display_name: string;
  gender: 'M' | 'F' | 'U';
  rfm_code: string | null;
  business_segment: string | null;
  trigger_code: string | null;
  trigger_reason: string | null;
  next_best_service: string | null;
  visit_verdict_90d: string;
  expected_spend_90d: number | null;
  value_at_risk_rub: number | null;
  priority_score: number | null;
  recency_days: number | null;
  ltv_actual: number;
  message_status: 'DRAFT' | 'APPROVED' | 'SENT' | null;
}

export type QueueSort = 'priority' | 'risk_high' | 'last_visit';

export interface ServiceRecommendation {
  name: string;
  reason: string;
  price_group: string;
  price: {
    rub: number | null;
    source: 'patient_history' | 'service_history' | 'demo_tariff' | 'unavailable';
    samples: number;
  };
}

export interface MessageDraft {
  message_id: number;
  trigger_code?: string;
  tone_style: string;
  body_text: string;
  from_cache?: boolean;
  llm_provider?: string;
  llm_reason?: string | null;
  status: 'DRAFT' | 'APPROVED' | 'SENT';
  updated_at: string;
}

export interface PatientDetail {
  test_telegram_available?: boolean;
  booking_url: string;
  churn_prob: number | null;
  churn_prob_30d: number | null;
  churn_prob_180d: number | null;
  patient_id: number;
  report_cutoff: string | null;
  care_timeline: { since: string; norm_days: number; elapsed_days: number } | null;
  first_name: string | null;
  gender: 'M' | 'F' | 'U';
  first_visit_date: string | null;
  last_visit_date: string | null;
  total_visits: number;
  paid_visits: number;
  empty_visits: number;
  ltv_actual: number;
  ltv_conditional: number;
  avg_check: number | null;
  recency_days: number | null;
  rfm_code: string | null;
  business_segment: string | null;
  unfinished_treatment_flag: boolean;
  trigger_code: string | null;
  trigger_reason: string | null;
  next_best_service: string | null;
  recommended_tone: string | null;
  next_action: string;
  visit_outlook: {
    explanation: string;
    as_of: string | null;
    horizons: { days: 30 | 90 | 180; verdict: string; reason: string | null }[];
  };
  service_recommendations: ServiceRecommendation[];
  is_demo: boolean;
  expected_spend_90d: number | null;
  value_at_risk_rub: number | null;
  priority_score: number | null;
  visit_history: {
    visit_id: number;
    visit_date: string;
    total_visit_sum: number | null;
    services_count: number;
    empty_reason_code: string | null;
    services: { category: string; subcategory: string; doctor_code: string; amount: number }[];
  }[];
  draft: MessageDraft | null;
}

export interface DemoPatient {
  first_name: string | null;
  reminder: string | null;
  visits: { visit_date: string; categories: string[] }[];
  appointment_requested_at: string | null;
  booking_url?: string;
  telegram_channel_url?: string;
}

export interface DemoAppointment {
  patient_id: number;
  first_name: string | null;
  requested_at: string;
}

export interface DataQuality {
  total_visits: number;
  empty_visits: number;
  paid_visits: number;
  free_with_services: number;
  reasons: { code: string; cards: number }[];
}

export type RoiAudience = 'triggers' | 'segments' | 'top_risk' | 'all_risk';

export interface EtlLogsResponse {
  watcher_status: string;
  pending_jobs: number;
  mart_updated_at: string | null;
  batches: {
    batch_id: string;
    started_at: string;
    files: number;
    parsed_rows: number;
    ok: number;
    warning: number;
    skipped: number;
    error: number;
    identity_review: number;
  }[];
  recent_events: {
    event_id: number;
    module: string;
    batch_id: string | null;
    event: string;
    duration_ms: number;
    metric: number | null;
    created_at: string;
  }[];
}

export interface RoiScenario {
  target_patients: number;
  avg_check_rub: number;
  expected_returned: number;
  conversion_pct: number;
  extra_revenue_rub: number;
  extra_margin_rub: number;
  campaign_cost_rub: number;
  net_profit_rub: number;
  roi_pct: number | null;
  payback_days: number | null;
}

export interface RoiResponse extends RoiScenario {
  assumptions: {
    conversion_pct: number;
    contact_cost_rub: number;
    avg_margin_pct: number;
    platform_monthly_cost_rub: number;
    trigger_filter: string | null;
  };
  scenarios: {
    conservative: RoiScenario;
    base: RoiScenario;
    optimistic: RoiScenario;
  };
}
