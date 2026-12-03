export type AssistantArea = 'dashboard' | 'queue' | 'roi' | 'upload';

export interface RoiSnapshot {
  patients: number;
  audience: number;
  checks: number;
  lift: number;
  margin: number;
  contact: number;
  fixed: number;
  date_from: string | null;
  date_to: string | null;
  as_of: string | null;
  demo: boolean;
}

export interface DraftContext {
  trigger: string | null;
  tone: 'care_neutral' | 'care_warm' | 'care_parent' | 'care_neutral_parent';
}

export interface AssistantEditor {
  key: number;
  text: string;
  draft: DraftContext;
  apply: (text: string) => boolean;
}

export type AssistantAction = 'roi' | 'break_even' | 'contact_scenario' | 'draft' | 'clinical_reason';

export interface AssistantRequest {
  question: string;
  area: AssistantArea;
  roi?: RoiSnapshot | null;
  draft?: DraftContext;
  history?: {question:string; answer:string}[];
  action?: AssistantAction;
}

export interface AssistantReply {
  answer: string;
  source: 'local' | 'gigachat' | 'template';
  draft: string | null;
}
