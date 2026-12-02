import { useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { CircleHelp, Clock3, Route } from 'lucide-react';
import type { Journey } from '../api/types';
import { api, fmtRub } from '../api/client';

export const routes = {
  prosthetics: 'Ортопедия', implants: 'Имплантация и костная пластика', orthodontics: 'Ортодонтия',
} as const;

export function TreatmentRoute({ route, onPick, onQueue }: {
  route: Journey; onPick: (route: Journey) => void; onQueue: (route: Journey) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const query = useQuery({ queryKey: ['journey', route], queryFn: async () => ({route, summary: await api.getJourney(route)}), placeholderData: keepPreviousData });
  const data = query.data?.summary;
  const shownRoute = query.data?.route ?? route;
  const windowText = shownRoute === 'prosthetics' ? 'более 45 дней' : 'от ' + data?.min_days + ' дней';
  const explanation = {
    prosthetics: 'Ищем последний визит с временной конструкцией. Проверяем, появилась ли постоянная конструкция в тот же день или позже.',
    implants: 'Ищем последнюю установку импланта. Последующее постоянное протезирование считаем признаком завершения. В данных нет привязки услуги к конкретному зубу.',
    orthodontics: 'Ищем последний старт лечения или контрольный визит. Проверяем, был ли после него или в тот же день визит со снятием аппарата или ретенцией.',
  };
  const estimate = { prosthetics: 'медианный чек постоянной конструкции', implants: 'средний чек последующего протезирования', orthodontics: 'средние начисления за контроль на пациента за квартал с такими визитами' };
  return <section className="panel route-panel" aria-busy={query.isPlaceholderData}>
    <div className="panel-heading"><div><div className="section-icon"><Route size={18}/></div><h2>Маршрут лечения</h2></div>
      <div className="route-tabs" aria-label="Направление маршрута">{(Object.keys(routes) as Journey[]).map(k =>
        <button type="button" key={k} aria-pressed={route === k} onClick={() => onPick(k)}>{routes[k].split(' ')[0]}</button>)}</div></div>
    {query.isError ? <button type="button" onClick={() => query.refetch()}>Повторить загрузку маршрута</button> : !data ? <p>Загрузка этапов…</p> : <>
      <div className="stage-grid">{data.steps.map((step, i) => <article className={'stage stage-' + i} key={step.title}>
        <small>Шаг {i + 1} · {['Старт','Промежуточный этап','Завершение'][i]}</small>
        <h3>{step.title}</h3>
        <dl><div><dt>Пациенты</dt><dd>{step.patients}</dd></div><div><dt>Позиций</dt><dd>{step.lines}</dd></div>
          <div><dt>Средняя позиция</dt><dd>{fmtRub(step.avg_line)}</dd></div><div><dt>Начисления</dt><dd>{fmtRub(step.amount)}</dd></div></dl>
      </article>)}</div>
      <div className="delay"><Clock3 size={19}/><div><strong>С задержкой · {data.count} чел.</strong><small>{windowText} ожидания</small></div>
        <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}><CircleHelp size={16}/>Как посчитано</button>
        {data.count > 0 && <button type="button" className="queue-link" disabled={query.isPlaceholderData} onClick={() => onQueue(route)}>Открыть в очереди</button>}</div>
      {expanded && <div className="method"><p>{explanation[shownRoute]} Если завершение отсутствует и ожидание составляет {windowText}, учитываем пациента один раз. Дата среза — {data.cutoff?.split('-').reverse().join('.') || '—'}.</p>
        <p><b>Объём незакрытых планов при 100 % доходимости · {fmtRub(data.potential)}</b> {data.unit_value == null ? 'Для оценки нужны платные визиты целевого этапа.' : 'Расчёт: ' + data.count + ' чел. × ' + fmtRub(data.unit_value) + ' (' + estimate[shownRoute] + ').'}</p></div>}
      <p className="route-foot">Сопутствующие манипуляции · {data.support.lines} поз. · {fmtRub(data.support.amount)}</p>
    </>}
  </section>;
}
