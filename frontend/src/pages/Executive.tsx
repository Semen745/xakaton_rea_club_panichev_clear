import { useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { CalendarDays, Check, ChevronDown, CircleAlert, Clock3, Files, Mail, Users, Wallet } from 'lucide-react';
import type { EChartsOption } from 'echarts';
import { api, fmtRub } from '../api/client';
import type { ExecutiveReport } from '../api/client';
import { EChartBox } from '../components/EChartBox';
import { Dashboard } from './Dashboard';
import './Executive.css';

type Period = NonNullable<ExecutiveReport['period']>;
type Props = React.ComponentProps<typeof Dashboard> & {
  month: string; setMonth: (month: string) => void; onDrafts: () => void; onUpload: () => void;
};
const integer = new Intl.NumberFormat('ru-RU');
const percent = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1 });
const date = (value: string, options: Intl.DateTimeFormatOptions) =>
  new Date(value.slice(0,10) + 'T12:00:00Z').toLocaleDateString('ru-RU', {...options, timeZone:'UTC'});
const range = (a: string, b: string) => Number(a.slice(-2)) + '–' + date(b, {day:'numeric', month:'long'});
const monthLabel = (d: string) => date(d, {month:'long',year:'numeric'}).replace(' г.', '');
function months(first: string, last: string) {
  const result: string[] = [];
  const d = new Date(last.slice(0,7) + '-01T12:00:00Z');
  while (d.toISOString().slice(0,7) >= first.slice(0,7)) {
    result.push(d.toISOString().slice(0,7));
    d.setUTCMonth(d.getUTCMonth()-1);
  }
  return result;
}

function Delta({ value, base, rubles }: {value: number; base?: number; rubles?: boolean}) {
  if (base == null) return <small>Нет данных для сравнения</small>;
  const diff = value - base;
  const sign = diff > 0 ? '+' : '';
  return <small><b className={'movement ' + (diff < 0 ? 'fall' : 'rise')}>{sign}{integer.format(diff)}{rubles ? ' ₽' : ' чел.'}</b>
    {rubles && base > 0 && <span> · {sign}{percent.format(diff/base*100)} %</span>}</small>;
}

function RevenueChart({p}: {p: Period}) {
  const [compare,setCompare] = useState(false);
  const [table,setTable] = useState(false);
  const first = Number(p.start.slice(-2)), last = Number(p.end.slice(-2));
  const priorEnd = Number(p.previous_end.slice(-2));
  const comparing = compare && !!p.prior_daily;
  const count = (comparing ? Math.max(last,priorEnd) : last) - first + 1;
  const days = Array.from({length:count}, (_,i) => first + i);
  function cumulative(values: Record<number,number>, end: number) {
    let sum = 0;
    return days.map(d => d > end ? null : (sum += values[d] || 0));
  }
  const points = cumulative(p.daily,last);
  const prior = cumulative(p.prior_daily || {},priorEnd);
  const max = Math.max(...points.map(Number), ...(comparing ? prior.map(Number) : []));
  const divisor = max >= 1e6 ? 1e6 : max >= 1000 ? 1000 : 1;
  const unit = divisor === 1e6 ? 'млн ₽' : divisor === 1000 ? 'тыс. ₽' : '₽';
  const option: EChartsOption = {
    animation:false, textStyle:{fontFamily:'system-ui, sans-serif'},
    tooltip:{trigger:'axis', confine:true, renderMode:'richText', valueFormatter:v=>fmtRub(Number(v))},
    grid:{top:18,right:14,bottom:28,left:45},
    xAxis:{type:'category',data:days.map(String),boundaryGap:false, axisLabel:{color:'#655e54',hideOverlap:true,showMaxLabel:true},axisLine:{lineStyle:{color:'#d5cfc3'}},axisTick:{show:false}},
    yAxis:{type:'value', min:0, splitNumber:4, axisLabel:{color:'#655e54',formatter:v=>percent.format(v/divisor)},splitLine:{lineStyle:{type:'dashed',color:'#e6e1d9'}}},
    series:[{name:range(p.start,p.end),type:'line',data:points,showSymbol:days.length===1, itemStyle:{color:'#4c6b58'},lineStyle:{width:3},areaStyle:{color:{type:'linear',x:0,y:0,x2:0,y2:1,colorStops:[{offset:0,color:'#b9c9b1'},{offset:1,color:'#fafaf5'}]}}},
      ...(comparing ? [{name:range(p.previous_start,p.previous_end),type:'line' as const,data:prior,showSymbol:false,lineStyle:{type:'dashed' as const,width:2},color:'#886947'}] : [])]
  };
  return <section className="ex-panel ex-chart" id="ex-chart" tabIndex={-1}><div className="ex-section-title"><h2>Динамика начислений</h2><button type="button" className="ex-link" aria-pressed={table} onClick={()=>setTable(!table)}>{table?'График':'Таблица'}</button></div>
    <p>Нарастающим итогом · {unit}</p>
    {table ? <div className="ex-table"><table><caption>Начисления по дням, ₽</caption><thead><tr><th>День</th><th>{range(p.start,p.end)}</th>{comparing && <th>{range(p.previous_start,p.previous_end)}</th>}</tr></thead><tbody>{days.map((day,i)=><tr key={day}><td>{day}</td><td>{fmtRub(points[i])}</td>{comparing && <td>{fmtRub(prior[i])}</td>}</tr>)}</tbody></table></div> :
    <div role="img" aria-label={'Начисления на конец периода: ' + fmtRub(p.current[0])}><EChartBox option={option} height={204}/></div>}
    <div className="ex-chart-foot"><span className="ex-legend">{range(p.start,p.end)}</span>{p.previous && <label><input type="checkbox" checked={compare} onChange={e=>setCompare(e.target.checked)}/>Сравнить с {range(p.previous_start,p.previous_end)}</label>}</div>
  </section>;
}

export function Executive({month,setMonth,onDrafts,onUpload,...drill}:Props) {
  const [breakdown,setBreakdown] = useState<'categories'|'segments'|'doctors'>('categories');
  const [all,setAll] = useState(false);
  const [deep,setDeep] = useState(false);
  const result = useQuery({queryKey:['executive',month],queryFn:()=>api.getExecutive(month),placeholderData:keepPreviousData});
  const model = useQuery({queryKey:['model-metrics'],queryFn:api.getModelMetrics});
  const data=result.data;
  if (!data) return <section className="ex-panel" role="status"><h1>Показатели клиники</h1>{result.isError ? <><p>Не удалось получить данные клиники.</p><button type="button" className="ex-action" onClick={()=>result.refetch()}>Повторить загрузку</button></> : <p>Загружаем показатели…</p>}</section>;
  const p = data.period;
  const categories = p?.[breakdown] || [];
  const tabs = {categories:'Направления', segments:'Пациенты', doctors:'Врачи'} as const;
  const breakdownTitle = {categories:'Начисления по направлениям',segments:'Пациенты по текущим сегментам',doctors:'Начисления по врачам'}[breakdown];
  function openDetail(target: 'chart'|'segments') {
    if (target === 'segments') setBreakdown('segments');
    document.getElementById(target === 'chart' ? 'ex-chart' : 'ex-breakdown')?.focus({preventScroll:true});
  }
  const total = categories.reduce((s,c)=>s+c[1],0);
  return <div className="ex">
    <header className="ex-heading"><div><h1>Показатели клиники</h1><p><Clock3 size={14}/>{(model.data?.is_demo_mode ?? data.demo) && 'Демоданные · '}{data.updated ? 'Обновлено ' + new Date(data.updated).toLocaleString('ru-RU',{day:'numeric',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit'}) : 'Дата обновления недоступна'}</p></div>
    {data.first && data.last && <label className="ex-period"><CalendarDays size={17}/><select aria-label="Отчётный месяц" value={month || data.last.slice(0,7)} onChange={e=>{setMonth(e.target.value);setAll(false);}}>{months(data.first,data.last).map(m=><option key={m} value={m}>{monthLabel(m+'-01')}</option>)}</select><ChevronDown size={15}/></label>}</header>
    <div className="ex-metrics">
      <article className="ex-stat ex-primary"><div className="contours" aria-hidden="true">{Array.from({length:14},(_,i)=><i key={i} style={{inset:i*5}}/>)}</div><div className="ex-stat-title"><Wallet/>Начисления</div><strong>{p ? <button type="button" className="ex-value" title="Посмотреть динамику начислений" onClick={()=>openDetail('chart')}>{fmtRub(p.current[0])}</button> : '—'}</strong>{p && <Delta value={p.current[0]} base={p.previous?.[0]} rubles/>}<span>{p ? range(p.start,p.end) : 'Нет визитов'}{p?.previous && ' · к ' + range(p.previous_start,p.previous_end)}</span></article>
      <article className="ex-stat"><div className="ex-stat-title"><Users/>Пациенты с платным визитом</div><strong>{p ? <button type="button" className="ex-value" title="Посмотреть сегменты пациентов" onClick={()=>openDetail('segments')}>{integer.format(p.current[1])}</button> : '—'}</strong>{p && <Delta value={p.current[1]} base={p.previous?.[1]}/>}<span>{p?.previous ? 'К периоду ' + range(p.previous_start,p.previous_end) : p ? range(p.start,p.end) : 'Нет визитов'}</span></article>
      <article className="ex-stat"><div className="ex-stat-title"><Mail/>Ожидают согласования</div><strong>{integer.format(data.drafts)}</strong><button type="button" className="ex-link" onClick={onDrafts}>Открыть черновики</button><span>По одному письму на пациента · сейчас</span></article>
    </div>
    <div className="ex-middle">{p ? <RevenueChart p={p}/> : <section className="ex-panel"><h2>Динамика начислений</h2><p>За выбранный период визитов нет.</p></section>}
    <section className="ex-panel ex-attention"><h2>Требует внимания</h2><p>Текущие задачи клиники</p>
    {data.drafts>0 && <div className="task"><Mail/><div><b>Письма на согласовании</b><span>{data.drafts} в очереди</span><button type="button" className="ex-link" onClick={onDrafts}>Проверить письма</button></div></div>}
    {data.errors>0 && <div className="task"><CircleAlert/><div><b>Ошибки последней загрузки</b><span>Файлов с ошибкой: {data.errors}</span><button type="button" className="ex-link" onClick={onUpload}>Проверить загрузку</button></div></div>}
    {!data.drafts && !data.errors && <div className="task ex-clear"><Check/><div><b>Всё разобрано</b><span>Нет черновиков и ошибок в последней загрузке.</span></div></div>}
    {p?.categories[0] && <div className="ex-leader"><small>Лидер по начислениям · {range(p.start,p.end)}</small><b>{p.categories[0][0]}</b><span>{fmtRub(p.categories[0][1])} · {percent.format(100*p.categories[0][1]/p.categories.reduce((sum,c)=>sum+c[1],0))} % суммы услуг</span></div>}
    </section></div>
    <section id="ex-breakdown" tabIndex={-1} className="ex-panel ex-ranking"><div className="ex-section-title"><div><h2>{breakdownTitle}</h2><p>{p ? range(p.start,p.end) + (breakdown==='segments' ? ' · уникальные пациенты с платным визитом' : ' · доля в сумме услуг') : 'Нет данных за период'}</p></div>{categories.length>5 && <button type="button" className="ex-action" onClick={()=>setAll(!all)}>{all?'Свернуть':'Показать все ('+categories.length+')'}</button>}</div>
    <div className="breakdown-tabs" aria-label="Разбор показателей">{(Object.keys(tabs) as (keyof typeof tabs)[]).map(k=><button type="button" key={k} aria-pressed={k===breakdown} onClick={()=>{setBreakdown(k);setAll(false);}}>{tabs[k]}</button>)}</div>
    {categories.length ? <ol>{categories.slice(0,all?undefined:5).map(([name,value])=><li key={name}><b>{name}</b><span className="ex-bar"><i style={{width:100*value/categories[0][1]+'%'}}/></span><strong>{breakdown==='segments' ? integer.format(value)+' чел.' : fmtRub(value)}</strong><small>{percent.format(value/total*100)} %</small></li>)}</ol> : <p>За период нет данных для этого разреза.</p>}</section>
    {model.data && <details className="ex-panel ex-model">
      <summary>{model.data.is_demo_mode ? 'Качество прогноза на демоданных' : model.data.data_source === 'real' ? 'Качество прогноза на реальных данных клиники' : 'Качество прогноза'}</summary>
      {model.data.metrics?.trained_at && <p>Обучено {new Date(model.data.metrics.trained_at).toLocaleString('ru-RU')}</p>}
      <div className="ex-table"><table><thead><tr><th>Горизонт</th><th>ROC-AUC</th><th>Brier</th><th>ECE</th></tr></thead><tbody>
        {([30,90,180] as const).map(days=>{
          const row = model.data?.metrics?.quality_by_horizon[days];
          return <tr key={days}><th scope="row">{days} дней</th>{[row?.roc_auc,row?.brier,row?.ece].map((value,index)=><td key={index}>{value == null ? '—' : value.toLocaleString('ru-RU',{minimumFractionDigits:4,maximumFractionDigits:4})}</td>)}</tr>;
        })}
      </tbody></table></div>
      {!model.data.metrics && <p>Метрики для текущей базы появятся после обучения модели.</p>}
    </details>}
    <details className="ex-deep" onToggle={e=>setDeep(e.currentTarget.open)}><summary><Files size={18}/>Подробная аналитика<ChevronDown size={16}/></summary>{deep && <Dashboard {...drill}/>}</details>
  </div>;
}
