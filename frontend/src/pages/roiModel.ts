export interface Cohort {
  segment: string;
  trigger: string;
  recency: string;
  clinical_segment: boolean;
  top_risk: boolean;
  top_risk_paying: boolean;
  patients: number;
  paying: number;
  visits: number;
  amount: number;
  expected_checks: number;
}
export interface VisitPeriod {
  date_from: string;
  date_to: string;
}

export interface CohortReport {
  period: VisitPeriod | null;
  as_of: string | null;
  updated: string | null;
  demo: boolean;
  rows: Cohort[];
}
export interface Assumptions {
  lift: number;
  margin: number;
  contact: number;
  fixed: number;
}
export const defaults: Assumptions = {lift:12, margin:42, contact:65, fixed:25000};
export function totals(rows: Cohort[]) {
  return rows.reduce((a,r)=>({
    patients:a.patients+r.patients, paying:a.paying+r.paying,
    visits:a.visits+r.visits, amount:a.amount+r.amount, checks:a.checks+r.expected_checks
  }),{patients:0,paying:0,visits:0,amount:0,checks:0});
}

export function scenario(base: ReturnType<typeof totals>, assumptions: Assumptions, audience = base.patients) {
  const {lift, margin, contact, fixed} = assumptions;
  const ticket = base.patients ? base.checks/base.patients : null;
  const n = base.patients;
  const returns = n*lift/100;
  const revenue = ticket === null ? null : base.checks*lift/100;
  const contribution = revenue === null ? null : revenue*margin/100;
  const outreach = n*contact;
  const share = audience ? n/audience : 0;
  const allocated = fixed*share;
  const cost = outreach+allocated;
  const net = contribution === null ? null : contribution-cost;
  const perReturn = ticket === null ? 0 : ticket*margin/100;
  const breakEven = !n || ticket === null ? null : cost === 0 ? 0 : perReturn > 0 ? Math.ceil(cost/perReturn) : null;
  return {ticket, returns, revenue, contribution, outreach, cost, net, share, allocated,
    roi:net !== null && cost>0 ? net/cost*100 : null,
    breakEven, threshold:perReturn > 0 ? cost/(perReturn*n)*100 : null,
    paybackDays:contribution !== null && contribution > 0 ? Math.ceil(cost*90/contribution) : null};
}
