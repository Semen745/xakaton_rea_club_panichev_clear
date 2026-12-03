import { useEffect, useRef, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import type { EChartsOption } from 'echarts';
import { Wallet, ReceiptText, Users, ShieldAlert, ChartColumn, ChartBar, SlidersHorizontal, CalendarDays } from 'lucide-react';
import { api, fmtRub } from '../api/client';
import type { Journey, MonthlyPoint, ServiceTransition } from '../api/types';
import type { VisitPeriod } from './roiModel';
import { EChartBox } from '../components/EChartBox';
import { routes, TreatmentRoute } from '../components/TreatmentRoute';

const number = (n: number, digits = 0) => n.toLocaleString('ru-RU', { maximumFractionDigits: digits });
const millions = (n: number) => number(n / 1e6, 2);
const money = (n: number | null) => n != null && Math.abs(n) >= 1e6 ? millions(n) + ' млн ₽' : fmtRub(n);
const monthName = (s: string) => new Date(s + '-01T12:00:00Z').toLocaleDateString('ru-RU', { month: 'short', timeZone: 'UTC' }).replace('.', '');

function monthlyWindow(points: MonthlyPoint[], end: string) {
  if (!end) return [];
  const last = new Date(end + '-01T12:00:00Z');
  const lookup = new Map(points.map(p => [p.month, p]));
  return Array.from({ length: 12 }, (_, i) => {
    const date = new Date(Date.UTC(last.getUTCFullYear(), last.getUTCMonth() - 11 + i, 1));
    const month = date.toISOString().slice(0, 7);
    return lookup.get(month) || { month, revenue: 0, paid_visits: 0, empty_visits: 0 };
  });
}

function MonthlyChart({ points }: { points: MonthlyPoint[] }) {
  const [compact, setCompact] = useState(() => window.matchMedia('(max-width:639px)').matches);
  useEffect(() => {
    const media = window.matchMedia('(max-width:639px)');
    const update = () => setCompact(media.matches);
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, []);
  if (!points.length) return <p>Пока нет визитов за период.</p>;
  const max = points.reduce((a,b) => a.revenue >= b.revenue ? a : b);
  const min = points.reduce((a,b) => a.revenue <= b.revenue ? a : b);
  const first = points[0], last = points[points.length - 1];
  const change = first.revenue > 0 ? (last.revenue / first.revenue - 1) * 100 : null;
  const option: EChartsOption = {
    animation: false,
    textStyle: {fontFamily: 'Segoe UI, sans-serif', color: '#635d54'},
    tooltip: { trigger: 'axis', confine: true, renderMode: 'richText' },
    grid: {top: 36, bottom: 30, left: 33, right: 32},
    xAxis: {type: 'category', data: points.map(p => p.month), axisLabel: {formatter: monthName, interval: 0, fontSize: 11}, axisTick: {show:false}, axisLine: {lineStyle:{color:'#d9cfc2'}}},
    yAxis: [{type: 'value', splitNumber: 4, axisLabel: {formatter: (v:number) => number(v / 1e6, 1)}, splitLine:{lineStyle:{color:'#e8e0d6',type:'dashed'}}}, {type:'value',splitNumber:4,axisLabel:{color:'#3e6b5c'},splitLine:{show:false}}],
    series: [{name: 'Начисления, ₽', type:'bar', barMaxWidth:30, data:points.map(p=>({value:p.revenue, itemStyle:{color:p.revenue === max.revenue ? '#403b34' : '#c7b293'}})),
      itemStyle:{borderRadius:[4,4,0,0]}, label:{show:true,position:'top',fontSize:10,color:'#534b41',formatter:p=>millions(Number(p.value))}},
      {name:'Платные визиты',type:'line', yAxisIndex:1, data:points.map(p=>p.paid_visits), showSymbol:false, lineStyle:{width:2,type:'dashed'},color:'#3e6b5c'}],
  };
  return <>{compact ? <div className="monthly-mobile"><div className="month-row"><span>Месяц</span><span></span><span>млн ₽</span><span>Визиты</span></div>
    {points.map(p => <div key={p.month} className="month-row"><span>{monthName(p.month)}</span>
      <span className="bar-track"><i style={{width:(max.revenue ? 100*p.revenue/max.revenue : 0)+'%'}}/></span>
      <b>{millions(p.revenue)}</b><span>{p.paid_visits}</span></div>)}</div> :
    <><div className="chart-key"><span><i/>Начисления, млн ₽</span><span><i/>Платные визиты</span></div>
    <div className="chart-scroll" aria-label="График за 12 месяцев"><div><EChartBox option={option} height={220}/></div></div></>}
    <div className="chart-summary"><div><small>Пик · {monthName(max.month)}</small><b>{money(max.revenue)}</b></div>
    <div><small>Минимум · {monthName(min.month)}</small><b>{money(min.revenue)}</b></div>
    <div><small>К первому месяцу</small><b>{change == null ? '—' : (change > 0 ? '+' : '') + number(change, 1) + ' %'}</b></div></div></>;
}

export function Dashboard({ onSegment, onJourney, onTransition }: {
  onSegment: (s: string) => void;
  onJourney: (j: Journey) => void;
  onTransition: (link: ServiceTransition) => void;
}) {
  const [period, setPeriod] = useState<VisitPeriod>();
  const [periodError, setPeriodError] = useState('');
  const [category, setCategory] = useState('');
  const [route, setRoute] = useState<Journey>('orthodontics');
  const base = useQuery({ queryKey: ['overview', ''], queryFn: () => api.getOverview() });
  const view = useQuery({
    queryKey: ['dashboard-detail', category, period],
    queryFn: async () => {
      const [overview, portfolio] = await Promise.all([
        api.getOverview(category || undefined, period), api.getPortfolio(category || undefined, period),
      ]);
      return {category, overview, portfolio, period};
    },
    placeholderData: keepPreviousData,
  });
  const lastView = useRef<typeof view.data>(undefined);
  useEffect(() => {
    if (view.data && !view.isPlaceholderData) lastView.current = view.data;
  }, [view.data, view.isPlaceholderData]);
  const shown = view.data ?? lastView.current;
  const p = shown?.portfolio, o = shown?.overview;
  const keys = Object.keys(routes) as Journey[];
  function pick(c: string) {
    setCategory(c);
    const key = keys.find(k => routes[k] === c);
    if (key) setRoute(key);
  }
  if ((!base.data && base.isError) || (!shown && view.isError)) return <section className="panel"><h2>Не удалось загрузить аналитику</h2>
    <button type="button" onClick={() => {base.refetch(); view.refetch();}}>Повторить загрузку</button></section>;
  if (!o || !p || !base.data) return <p role="status">Загрузка аналитики…</p>;
  const months = base.data.monthly_series;
  const end = months[months.length - 1]?.month || '';
  const points = shown?.period ? o.monthly_series : monthlyWindow(o.monthly_series, end);
  const forecastDate = o.forecast_as_of?.split('-').reverse().join('.');
  const monthCaption = (m: string) => monthName(m) + ' ' + m.slice(0,4);
  const kpis = [
    {label:'Начисления за период', value:money(o.total_revenue), detail:number(o.total_visits) + ' визитов', icon:Wallet, hint:fmtRub(o.total_revenue)},
    {label:'Средний платный чек', value:fmtRub(o.avg_paid_check), detail:'По оплаченным визитам', icon:ReceiptText},
    {label:shown?.category ? 'Доля в выручке' : 'Уникальные пациенты', value:shown?.category ? number(o.revenue_share_pct,1) + ' %' : number(o.unique_patients),
      detail:shown?.category ? number(o.unique_patients) + ' пациентов' : number(o.paid_visits) + ' платных визитов', icon:Users},
    {label:'Выручка под риском', value:money(o.value_at_risk_rub),detail:forecastDate ? '90 дн. · Срез витрины ' + forecastDate : 'Прогноз на 90 дней',icon:ShieldAlert,hint:fmtRub(o.value_at_risk_rub)},
  ];
  return <div className="overview" aria-busy={view.isPlaceholderData}>
    <div className="page-heading"><div><h1>Дашборд руководителя</h1><p>{shown?.period ? [shown.period.date_from, shown.period.date_to].map(day=>day.split('-').reverse().join('.')).join(' — ') : months.length ? monthCaption(months[0].month) + ' — ' + monthCaption(end) : 'Пока нет визитов'}{p.is_demo_mode && ' · Демоданные'}</p></div>
      <label className="filter"><SlidersHorizontal size={16}/><select aria-label="Категория услуг" value={category} onChange={e=>pick(e.target.value)}>
      <option value="">Все направления</option>{p.categories.map(c=><option key={c.category}>{c.category}</option>)}</select></label></div>
    <form className="overview-period" aria-labelledby="overview-period-title" onSubmit={event=>{
      event.preventDefault();
      const fields = new FormData(event.currentTarget);
      const start = String(fields.get('from') ?? '');
      const finish = String(fields.get('to') ?? '');
      if (start > finish) {
        setPeriodError('Дата окончания должна быть не раньше даты начала.');
        return;
      }
      setPeriodError('');
      setPeriod({date_from:start,date_to:finish});
    }} onChange={()=>{if(periodError)setPeriodError('');}} onReset={()=>{setPeriod(undefined);setPeriodError('');}}>
      <div className="overview-period-title">
        <span className="overview-period-icon"><CalendarDays size={18} aria-hidden="true"/></span>
        <span id="overview-period-title">Период визитов</span>
      </div>
      <div className="overview-period-dates">
        <label>Дата начала<input type="date" name="from" required/></label>
        <label>Дата окончания<input type="date" name="to" required
          aria-invalid={periodError ? true : undefined}
          aria-describedby={periodError ? 'overview-period-error' : undefined}/></label>
      </div>
      <div className="overview-period-actions">
        <button type="submit">Применить период</button>
        {period && <button type="reset">Вся история</button>}
      </div>
      {periodError && <p className="overview-period-error" id="overview-period-error" role="alert">{periodError}</p>}
    </form>
    {view.isError && <p role="status">Не удалось обновить выбранную категорию. <button type="button" className="ex-link" onClick={()=>view.refetch()}>Повторить</button></p>}
    <div className="kpi-grid">{kpis.map(({label,value,detail,icon:Icon,hint},i)=><article className={'kpi kpi-' + i} key={label} title={hint}>
      <div><span>{label}</span><Icon size={17}/></div><strong>{value}</strong><small>{detail}</small></article>)}</div>
    <div className="chart-grid">
      <section className="panel"><div className="panel-heading"><div><div className="section-icon"><ChartColumn size={18}/></div><h2>Динамика начислений</h2></div></div>
        {points.length > 0 && <p className="panel-sub">{monthCaption(points[0].month)} — {monthCaption(points[points.length - 1].month)}</p>}<MonthlyChart points={points}/></section>
      <section className="panel"><div className="panel-heading"><div><div className="section-icon"><ChartBar size={18}/></div><h2>ABC-портфель</h2></div><small>{p.categories.length} направлений</small></div>
        <div className="abc-list">{p.categories.map(c=><button type="button" key={c.category} aria-pressed={category === c.category} className={category && c.category !== category ? 'muted' : ''} onClick={()=>pick(category === c.category ? '' : c.category)} title={fmtRub(c.amount)}>
          <span>{c.category}</span><span className="bar-track"><i style={{width: (p.categories[0]?.pct ? 100*c.pct/p.categories[0].pct : 0) + '%'}}/></span><b title={fmtRub(c.amount)}>{number(c.pct,1)} %</b></button>)}</div></section>
    </div>
    {(!category || keys.some(k => routes[k] === category)) ? <TreatmentRoute route={route} onPick={k => pick(routes[k])} onQueue={onJourney}/> :
      <section className="panel"><h2>Маршрут лечения</h2><p>Этапы доступны для трёх направлений.</p><div className="route-tabs">{keys.map(k=><button type="button" key={k} onClick={()=>pick(routes[k])}>{routes[k].split(' ')[0]}</button>)}</div></section>}
    <div className="chart-grid"><section className="panel"><h2>Сегменты пациентов (RFM)</h2>{forecastDate && <p className="panel-sub">Срез витрины {forecastDate}</p>}<div className="table-scroll"><table><thead><tr><th>Сегмент</th><th>Пациенты</th><th>За год</th><th>Риск, 90 дн.</th></tr></thead>
    <tbody>{p.segments_rfm.map(s=><tr key={s.segment}><td><button type="button" onClick={()=>onSegment(s.segment)}>{s.segment}</button></td><td>{number(s.patients)}</td><td>{money(s.annual_revenue)}</td><td>{money(s.value_at_risk)}</td></tr>)}</tbody></table></div></section>
      <section className="panel"><h2>Переходы между направлениями</h2>{p.top_associations.length ? p.top_associations.slice(0,6).map(a => <div key={a.antecedent+a.consequent} className="assoc">
        <b>{a.antecedent} → {a.consequent}</b>
        <p>{number(a.confidence * 100, 1)} % пациентов · в {number(a.lift, 1)} раза чаще среднего</p>
        <p title="Пациенты без перехода × доля переходов × средний чек следующего направления">
          {number(a.eligible_patients)} без перехода · средний чек {fmtRub(a.target_avg_check)} · ожидаемый резерв с учётом исторической конверсии {money(a.potential_rub)}</p>
        {a.eligible_patients > 0 && <button type="button" className="text-ilfa-teal underline" onClick={() =>
          onTransition({ antecedent: a.antecedent, consequent: a.consequent })}>В очередь</button>}
      </div>) : <p className="empty-note">В этой выборке пока мало повторяющихся переходов для оценки.</p>}</section></div>
    <section className="panel"><h2>Начисления по врачам</h2><div className="doctor-list">{p.doctors_top.map(d=><div key={d.doctor_code}><small>{d.doctor_code}</small><b>{money(d.amount)}</b><small>{d.lines} услуг · {d.patients} пациентов</small></div>)}</div>
    {!p.doctors_top.length && <p>По выбранному направлению визитов пока нет.</p>}</section>
  </div>;
}
