import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Coins, ListFilter, Percent, Wallet } from 'lucide-react';
import { api } from '../api/client';
import { defaults, scenario, totals } from './roiModel';
import type { Assumptions, CohortReport, VisitPeriod } from './roiModel';
import type { RoiSnapshot } from '../components/assistantContext';
import './Economics.css';

const numbers = new Intl.NumberFormat('ru-RU',{maximumFractionDigits:1});
const cash = new Intl.NumberFormat('ru-RU',{maximumFractionDigits:0});
const money = (v:number|null) => v===null ? '—' : cash.format(v)+' ₽';
const pct = (v:number|null) => v===null ? '—' : numbers.format(v)+' %';
const triggers:Record<string,string> = {
  IMPLANT_NO_CROWN:'Имплант без коронки', ORTHO_CONTROL:'Контроль ортодонтии',
  ENDO_FOLLOWUP:'Завершение эндодонтии', DIAG_NO_TREATMENT:'Диагностика без лечения',
  HYGIENE_OVERDUE:'Плановая профгигиена', PERIO_SUPPORT:'Поддержка пародонтологии', KIDS_CHECKUP:'Детский осмотр',
};
const fields = [
  {key:'lift',label:'Добавочный возврат',unit:'%',max:100,hint:'Доля аудитории, которая вернётся благодаря кампании сверх естественного возврата.'},
  {key:'margin',label:'Маржинальность услуг',unit:'%',max:100,hint:'Доля начислений после переменных затрат на оказание услуг.'},
  {key:'contact',label:'Контакт с пациентом',unit:'₽',max:1000000,hint:'Ставка 65 ₽ — сценарная оценка затрат на один контакт с пациентом. Она включает время администратора, доставку и инфраструктуру. Можно указать свою сумму.'},
  {key:'fixed',label:'Расходы на платформу',unit:'₽',max:1000000000,hint:'Фиксированный бюджет, распределяемый между сегментами.'}
] as const;
const segmentLabel = (segment: string) => segment === 'UNSEGMENTED' ? 'Без сегмента' : segment;
const initialInputs = {lift:String(defaults.lift),margin:String(defaults.margin),contact:String(defaults.contact),fixed:String(defaults.fixed)};
const emptyPeriod = {date_from:'', date_to:''};
const periodPresets = [30, 45, 90] as const;
type PeriodChoice = 'all' | 'custom' | typeof periodPresets[number];

function recentVisitPeriod(dateTo: string, days: number): VisitPeriod {
  const start = new Date(dateTo + 'T12:00:00Z');
  start.setUTCDate(start.getUTCDate() - days + 1);
  return {date_from: start.toISOString().slice(0, 10), date_to: dateTo};
}

function Worksheet({fullReport,onAssistantRoi}:{fullReport:CohortReport;onAssistantRoi:(value:RoiSnapshot|null)=>void}) {
  const [periodChoice, setPeriodChoice] = useState<PeriodChoice>('all');
  const [customPeriod, setCustomPeriod] = useState<VisitPeriod | null>(null);
  const [periodDraft, setPeriodDraft] = useState(emptyPeriod);
  const [periodError, setPeriodError] = useState('');
  const period = periodChoice === 'custom' ? customPeriod
    : typeof periodChoice === 'number' && fullReport.as_of
      ? recentVisitPeriod(fullReport.as_of, periodChoice)
      : null;
  const periodQuery = useQuery({
    queryKey: ['roi-cohorts', period],
    queryFn: () => api.getRoiCohorts(period),
    enabled: period !== null,
    placeholderData: previous => previous ?? fullReport,
  });
  const report = period && periodQuery.data ? periodQuery.data : fullReport;
  const shownPeriod = report.period;
  const periodLoading = period !== null && periodQuery.isFetching && periodQuery.isPlaceholderData;
  const periodFailed = period !== null && periodQuery.isError;
  const samePeriod = period?.date_from === periodDraft.date_from && period?.date_to === periodDraft.date_to;
  const hasDraft = Boolean(periodDraft.date_from || periodDraft.date_to);
  const [segment,setSegment] = useState('');
  const [trigger,setTrigger] = useState('*');
  const [payingOnly,setPayingOnly] = useState(false);
  const [inputs,setInputs] = useState(initialInputs);
  const [editor,setEditor] = useState<'audience'|'assumptions'>('audience');
  const audienceRows = report.rows.filter(row => {
    switch (trigger) {
      case 'all': return true;
      case '*': return !!row.trigger;
      case 'segments': return row.clinical_segment;
      case 'top_risk': return payingOnly ? row.top_risk_paying : row.top_risk;
      default: return row.trigger === trigger;
    }
  });
  const segmentRows = report.rows.filter(row => !segment || segment === row.segment);
  const filtered = audienceRows.filter(row => !segment || segment === row.segment);
  const base = totals(filtered);
  const all = totals(audienceRows);
  if (payingOnly) base.patients = base.paying;
  const audienceSize = payingOnly ? all.paying : all.patients;
  const assumptions = {} as Assumptions;
  const invalid = fields.filter(f=>{
    const raw=inputs[f.key].trim().replace(',','.');
    assumptions[f.key]=Number(raw);
    return !/^\d+(\.\d{1,2})?$/.test(raw) || assumptions[f.key]>f.max;
  });
  const valid = !invalid.length;
  const calc = valid ? scenario(base,assumptions,audienceSize) : null;
  const budget = base.patients > 0 ? calc?.cost ?? null : null;
  const available = base.patients>0 && calc?.net!=null;
  const net = available ? calc!.net : null;
  const {lift, margin, contact, fixed} = assumptions;
  const dateFrom = shownPeriod?.date_from ?? null;
  const dateTo = shownPeriod?.date_to ?? null;
  useEffect(() => {
    onAssistantRoi(valid && !periodLoading && !periodFailed ? {
      patients:base.patients, checks:Math.max(0,base.checks), audience:audienceSize, lift, margin, contact, fixed,
      date_from:dateFrom, date_to:dateTo, as_of:report.as_of, demo:report.demo,
    } : null);
  }, [onAssistantRoi, valid, periodLoading, periodFailed, base.patients, base.checks, audienceSize,
    lift, margin, contact, fixed, dateFrom, dateTo, report.as_of, report.demo]);
  const segments = Array.from(new Set([...fullReport.rows.map(r=>r.segment), 'UNSEGMENTED'])).sort((a,b)=>a.localeCompare(b,'ru'));
  const codes = Array.from(new Set(fullReport.rows.map(r=>r.trigger).filter(Boolean))).sort();
  const triggerName = ({'*':'Клинический повод', segments:'Незавершённое лечение и спящие', top_risk:'Топ-500 по риску ML'} as Record<string,string>)[trigger] ?? (triggers[trigger] || trigger || 'Без повода');
  const canBroadenAudience = valid && trigger !== 'all' && segmentRows.some(row => row.visits > 0);
  const unavailableReason = !valid
    ? 'Проверьте числовые поля в допущениях.'
    : !base.patients
      ? 'В этой выборке нет пациентов.'
      : 'В этой выборке нет платных визитов.';
  const breakdown = segments.map(name=>({name:segmentLabel(name),...totals(filtered.filter(r=>r.segment===name))}))
    .filter(r=>(payingOnly?r.paying:r.patients)>0).sort((a,b)=>(payingOnly?b.paying-a.paying:b.patients-a.patients));
  function clearPeriod() {
    setPeriodChoice('all');
    setCustomPeriod(null);
    setPeriodDraft(emptyPeriod);
    setPeriodError('');
  }
  function choosePeriod(value: string) {
    if (value === 'all') {
      clearPeriod();
      return;
    }
    setPeriodError('');
    if (value === 'custom') {
      setCustomPeriod(period);
      setPeriodDraft(period ?? emptyPeriod);
      setPeriodChoice('custom');
      return;
    }
    const days = periodPresets.find(preset => String(preset) === value);
    if (days !== undefined) setPeriodChoice(days);
  }
  function applyPeriod() {
    const {date_from, date_to} = periodDraft;
    if (!date_from || !date_to) {
      setPeriodError('Укажите обе даты.');
      return;
    }
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date_from) || !/^\d{4}-\d{2}-\d{2}$/.test(date_to)) {
      setPeriodError('Укажите даты с четырёхзначным годом.');
      return;
    }
    if (date_from > date_to) {
      setPeriodError('Дата окончания должна быть не раньше даты начала.');
      return;
    }
    setPeriodError('');
    setCustomPeriod(periodDraft);
  }
  function resetFilters() {
    setSegment('');
    setTrigger('all');
    setPayingOnly(false);
    clearPeriod();
  }
  const ledger = [
    ['Возвраты сверх обычного уровня', 'Аудитория ' + cash.format(base.patients) + ' чел. × ' + (valid ? pct(assumptions.lift) : '—'), available ? cash.format(calc!.returns)+' чел.' : '—'],
    ['Дополнительные начисления','Один платный визит на дополнительный возврат', money(available ? calc!.revenue : null)],
    ['Маржинальный доход','Дополнительные начисления × маржинальность',money(available ? calc!.contribution : null)],
    ['Расходы на контакты',cash.format(base.patients) + ' чел. × ' + money(valid ? assumptions.contact : null),money(valid && base.patients ? -calc!.outreach || 0 : null)],
    [(calc?.share ?? 0) >= .9999 ? 'Фиксированные расходы платформы' : 'Доля расходов платформы', (calc?.share ?? 0) >= .9999 ? 'За период кампании (90 дн.)' : calc ? pct(calc.share * 100) + ' от ' + money(assumptions.fixed) : 'По доле аудитории', money(valid && base.patients ? -calc!.allocated || 0 : null)],
    ['Бюджет кампании','Сумма двух статей затрат · база для ROI',money(budget)]
  ];
  return <div className="ex econ">
    <header className="ex-heading"><h1>Экономика и ROI</h1></header>
    {periodLoading && <p className="econ-period-status" role="status">Пересчитываем выбранный период. Пока показан предыдущий расчёт.</p>}
    {periodFailed && <div className="econ-period-status" role="alert">
      Не удалось загрузить выбранный период. Показан доступный расчёт.
      <button type="button" className="ex-link" onClick={()=>periodQuery.refetch()}>Повторить</button>
    </div>}
    <div className="ex-metrics" aria-live="polite">
      <article className="ex-stat ex-primary"><div className="contours" aria-hidden="true">{Array.from({length:14},(_,i)=><i key={i} style={{inset:i*5}}/>)}</div><div className="ex-stat-title"><Coins/>Эффект кампании</div><strong>{money(net)}</strong></article>
      <article className="ex-stat"><div className="ex-stat-title"><Percent/>ROI кампании</div><strong>{pct(available ? calc!.roi : null)}</strong>{available && !calc!.cost && <span>При нулевых затратах ROI не определён</span>}</article>
      <article className="ex-stat">
        <div className="ex-stat-title"><Wallet/>Бюджет кампании</div>
        <strong>{money(budget)}</strong>
      </article>
    </div>
    <div className="econ-work">
      <aside className="ex-panel econ-editor"><div className="ex-section-title"><h2>Настройка расчёта</h2><ListFilter size={18}/></div>
        <div className="breakdown-tabs"><button type="button" aria-pressed={editor==='audience'} onClick={()=>setEditor('audience')}>Аудитория</button><button type="button" aria-pressed={editor==='assumptions'} onClick={()=>setEditor('assumptions')}>Допущения</button></div>
        {editor==='audience' ? <div className="econ-fields">
        <label>Сегмент пациентов<select value={segment} onChange={e=>setSegment(e.target.value)}><option value="">Все сегменты</option>{segments.map(s=><option key={s} value={s}>{segmentLabel(s)}</option>)}</select></label>
        <label>Повод для связи<select value={trigger} onChange={e=>setTrigger(e.target.value)}><option value="all">Все пациенты</option><option value="*">Пациенты с клиническим поводом</option><option value="segments">Незавершённое лечение и спящие</option><option value="top_risk">Топ-500 по риску ML</option><option value="">Без повода</option>{codes.map(s=><option key={s} value={s}>{triggers[s] || s}</option>)}</select><small>По умолчанию выбраны пациенты с клиническим поводом для напоминания.</small></label>
        <label>
          <span id="roi-period-title">Период визитов для расчёта</span>
          <select value={periodChoice} onChange={event=>choosePeriod(event.target.value)}>
            <option value="all">Вся история</option>
            {periodPresets.map(days=><option key={days} value={days} disabled={!fullReport.as_of}>
              Последние {days} дней
            </option>)}
            <option value="custom">Свой период</option>
          </select>
        </label>
        {periodChoice === 'custom' && <form className="econ-period" onSubmit={event=>{event.preventDefault();applyPeriod();}}>
          <div className="econ-period-dates" role="group" aria-labelledby="roi-period-title">
            <label>Дата начала<input type="date" value={periodDraft.date_from} aria-invalid={Boolean(periodError)}
              aria-describedby={periodError ? 'roi-period-error' : undefined}
              onChange={event=>{setPeriodDraft({...periodDraft,date_from:event.target.value});setPeriodError('');}} /></label>
            <label>Дата окончания<input type="date" value={periodDraft.date_to} aria-invalid={Boolean(periodError)}
              aria-describedby={periodError ? 'roi-period-error' : undefined}
              onChange={event=>{setPeriodDraft({...periodDraft,date_to:event.target.value});setPeriodError('');}} /></label>
          </div>
          {periodError && <p id="roi-period-error" role="alert">{periodError}</p>}
          <div className="econ-period-actions">
            <button type="submit" className="ex-action" disabled={!hasDraft || samePeriod || periodLoading}>Применить период</button>
          </div>
        </form>}
        <label className="econ-check"><input type="checkbox" checked={payingOnly} onChange={e=>setPayingOnly(e.target.checked)}/>Только с платными визитами</label>
        <button type="button" className="ex-link" onClick={resetFilters}>Снять все фильтры</button></div> :
        <div className="econ-fields">{fields.map(f=><label key={f.key}>{f.label}<span className="econ-input"><input inputMode="decimal" aria-label={f.label} aria-invalid={invalid.includes(f)} value={inputs[f.key]} onChange={e=>setInputs({...inputs,[f.key]:e.target.value})}/><span>{f.unit}</span></span><small>{invalid.includes(f)?'Введите число от 0 до '+cash.format(f.max)+' с точностью до сотых.':f.hint}</small></label>)}<button type="button" className="ex-link" onClick={()=>setInputs(initialInputs)}>Вернуть исходные допущения</button></div>}
        <div className="econ-source"><h3>База расчёта</h3><dl><div><dt>В выборке</dt><dd>{base.patients} чел.</dd></div><div><dt>С платной историей</dt><dd>{base.paying} чел.</dd></div><div><dt>Платные визиты</dt><dd>{base.visits}</dd></div><div><dt>Средний чек на пациента</dt><dd>{money(base.patients?base.checks/base.patients:null)}</dd></div></dl></div>
      </aside>
      <div className="econ-results">
      <section className="ex-panel"><div className="ex-section-title"><h2>От начислений к эффекту</h2><button type="button" className="ex-link" onClick={()=>{setEditor('assumptions');requestAnimationFrame(()=>document.querySelector<HTMLInputElement>('.econ-input input')?.focus());}}>Изменить допущения</button></div>
      <p>{segmentLabel(segment) || 'Все сегменты'}{trigger !== 'all' && ' · ' + triggerName}{payingOnly && ' · с платной историей'}</p>
      {!available && <div className="econ-note" role="status">
        <p>{unavailableReason}</p>
        {canBroadenAudience && <button type="button" className="ex-link mt-1" onClick={()=>setTrigger('all')}>Снять фильтр по поводу связи</button>}
      </div>}
      <dl className="econ-ledger">{ledger.map(([label,hint,value])=><div key={label}><dt>{label}<small>{hint}</small></dt><dd>{value}</dd></div>)}<div className="econ-total"><dt>Эффект кампании<small>Маржинальный доход за вычетом затрат кампании</small></dt><dd>{money(net)}</dd></div></dl>
      {available && <p className="econ-foot">
        Точка безубыточности {calc!.breakEven == null ? '—' : cash.format(calc!.breakEven) + ' чел.'}
        {calc!.threshold != null && ' (' + pct(calc!.threshold) + ' возврата)'}.
        {' '}Окупаемость {calc!.paybackDays == null ? '—' : 'около ' + cash.format(calc!.paybackDays) + ' дн.'}
      </p>}
      <p className="econ-foot">Допущения: возврат {inputs.lift} %, маржа {inputs.margin} %, контакт {inputs.contact} ₽, фиксированные затраты {inputs.fixed} ₽.</p></section>
      <section className="ex-panel"><h2>Чувствительность к возврату</h2><p>Три варианта добавочного возврата при одинаковом бюджете. Шаг — 5 процентных пунктов, границы — от 0 до 100 %.</p>
      <div className="econ-scroll" tabIndex={0} aria-label="Сценарии кампании"><table><thead><tr><th>Сценарий</th><th>Возврат</th><th>Эффект</th><th>ROI</th></tr></thead><tbody>{['Нижний','Базовый','Верхний'].map((label,i)=>{
        const lift=Math.min(100,Math.max(0,assumptions.lift+(i-1)*5));
        const value=available?scenario(base,{...assumptions,lift},audienceSize):null;
        return <tr key={label} className={i===1?'econ-base':''}><th scope="row">{label}</th><td>{valid?pct(lift):'—'}</td><td>{money(value?.net??null)}</td><td>{pct(value?.roi??null)}</td></tr>;
      })}</tbody></table></div></section></div>
    </div>
    <details className="ex-panel econ-detail"><summary>Состав выборки и проверка данных <span>{base.patients} чел.</span></summary><p>Каждый пациент учитывается один раз. Сегмент и повод взяты из текущей аналитической витрины.</p>
    <div className="econ-scroll" tabIndex={0} aria-label="Состав выборки"><table><thead><tr><th>Сегмент</th><th>Пациенты</th><th>С оплатой</th><th>Платные визиты</th><th>Начисления по платным визитам</th></tr></thead><tbody>{breakdown.map(r=><tr key={r.name}><th scope="row">{r.name}</th><td>{payingOnly?r.paying:r.patients}</td><td>{r.paying}</td><td>{r.visits}</td><td>{money(r.amount)}</td></tr>)}</tbody><tfoot><tr><th>Итого</th><td>{base.patients}</td><td>{base.paying}</td><td>{base.visits}</td><td>{money(base.amount)}</td></tr></tfoot></table></div>
    <p>Средний чек на пациента учитывает индивидуальные средние чеки выбранной аудитории и нулевые значения для пациентов без платных визитов {shownPeriod?'за выбранный период':'за всю историю'}. Без платной истории: {base.patients-base.paying} чел. Для них ожидаемое начисление равно нулю.</p></details>
  </div>;
}

export function RoiCalculator({onAssistantRoi}:{onAssistantRoi:(value:RoiSnapshot|null)=>void}) {
  const query = useQuery({queryKey:['roi-cohorts'],queryFn:()=>api.getRoiCohorts()});
  if (query.data) return <Worksheet fullReport={query.data} onAssistantRoi={onAssistantRoi}/>;
  return <section className="ex-panel"><h1>Экономика и ROI</h1>{query.isError?<><p role="alert">Не удалось загрузить аналитику пациентов.</p><button type="button" className="ex-action" onClick={()=>query.refetch()}>Повторить загрузку</button></>:<p role="status">Загружаем состав аудитории…</p>}</section>;
}
