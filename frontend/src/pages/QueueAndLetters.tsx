import { approveTelegramReminder, CommunicationDesk } from '../components/CommunicationDesk';
import { llmReasons } from '../api/llmReasons';
import React, { useCallback, useEffect, useState } from 'react';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, fmtRub } from '../api/client';
import type { Journey, PatientDetail, QueueSort, ServiceTransition } from '../api/types';
import { routes } from '../components/TreatmentRoute';
import type { AssistantEditor, DraftContext } from '../components/assistantContext';
import './Operations.css';
import './Queue.css';

const TRIGGERS: Record<string, string> = {
  IMPLANT_NO_CROWN: 'Имплант без коронки',
  ORTHO_CONTROL: 'Контроль ортодонтии',
  ENDO_FOLLOWUP: 'Завершение эндодонтии',
  DIAG_NO_TREATMENT: 'Диагностика без лечения',
  HYGIENE_OVERDUE: 'Плановая профгигиена',
  PERIO_SUPPORT: 'Поддержка пародонтологии',
  KIDS_CHECKUP: 'Детский осмотр',
};

const TONES = [
  { id: 'care_neutral', label: 'Нейтральный' },
  { id: 'care_warm', label: 'Тёплый' },
  { id: 'care_parent', label: 'Для родителей' },
  { id: 'care_neutral_parent', label: 'Нейтральный (детский)' },
];

const MESSAGE_STATUS = { DRAFT: 'Черновик', APPROVED: 'Одобрено', SENT: 'Отправлено' };
const PRICE_SOURCE = {
  patient_history: 'По прошлым визитам пациента',
  service_history: 'По истории услуг в клинике',
  demo_tariff: 'Вымышленный тариф для демо',
  unavailable: '',
};
const PAGE_SIZE = 30;
const CHANNEL_NAMES: Record<string,string> = {TG:'Telegram', Tel:'Телефон'};

function calendarDate(value:string) {
  return new Date(value.slice(0,10)+'T12:00:00Z').toLocaleDateString('ru-RU',{day:'numeric',month:'short',year:'numeric',timeZone:'UTC'});
}

type QueueHorizon = 30 | 90;

function RiskBadge({value, horizon, expanded = false}: {value: number | null | undefined; horizon: QueueHorizon; expanded?: boolean}) {
  const title = `Прогноз модели: вероятность отсутствия платного визита в ближайшие ${horizon} дней.`;
  if (value == null) return <span className="q-risk" title="Прогноз ещё не рассчитан" aria-label="Прогноз ещё не рассчитан">—</span>;
  const level = value >= .7 ? 'high' : value >= .4 ? 'medium' : 'low';
  return <span className={'q-risk q-risk-' + level} title={title}>
    {expanded ? 'Вероятность ухода: ' : 'Уход: '}{Math.round(value * 100)}%{expanded && ` (${horizon} дн.)`}
  </span>;
}

function LetterEditor({detail, edits, onPreview, onAssistantEditor, openAssistant, showCard}:{
  detail:PatientDetail; edits:Map<number,string>; onPreview?:()=>void;
  onAssistantEditor:(editor:AssistantEditor|null)=>void; openAssistant:()=>void; showCard:()=>void;
}) {
  const qc = useQueryClient();
  const draft = detail.draft;
  const editable = draft?.status === 'DRAFT';
  const telegramApproval = detail.test_telegram_available || !detail.is_demo;
  const [tone,setTone] = useState(draft?.tone_style || detail.recommended_tone || 'care_neutral');
  const [notice,setNotice] = useState('');
  const [,refresh] = useState(0);
  const [undo,setUndo] = useState<{key:number; before:string; after:string}|null>(null);
  const editorField = React.useRef<HTMLTextAreaElement>(null);
  const [showDelivery,setShowDelivery] = useState(draft?.status === 'APPROVED' || draft?.status === 'SENT');
  const editKey = draft?.message_id ?? -detail.patient_id;
  const savedBody = draft?.body_text ?? '';
  const body = edits.get(editKey) ?? savedBody;
  const dirty = body !== savedBody;
  const canApprove = editable || dirty;

  const update = useMutation({
    mutationFn: async (action:'generate'|'approve'|'approve-only') => {
      if (action==='generate') return api.generateDraft(detail.patient_id,tone,!!draft);
      let activeDraft = draft;
      if (activeDraft?.status !== 'DRAFT') {
        activeDraft = await api.prepareManualDraft(detail.patient_id,tone,draft?.message_id);
        edits.delete(editKey);
        edits.set(activeDraft.message_id,body);
        qc.setQueryData<PatientDetail>(['patient',detail.patient_id], existing => existing
          ? {...existing,draft:activeDraft} : existing);
      }
      return action==='approve' && telegramApproval
        ? approveTelegramReminder(activeDraft.message_id,body.trim())
        : api.patchMessage(activeDraft.message_id,{body_text:body.trim(),status:'APPROVED'});
    },
    onSuccess: (res,action) => {
      edits.delete(editKey);
      edits.delete(res.message_id);
      qc.setQueryData<PatientDetail>(['patient',detail.patient_id], existing => existing ? {
        ...existing, draft:{...existing.draft,...res}
      } : existing);
      setNotice(action==='generate' ? 'Черновик готов.' : action==='approve' && telegramApproval
        ? 'Письмо одобрено. Отправка в Telegram запущена.'
        : 'Напоминание одобрено.');
      if (action!=='generate') setShowDelivery(true);
      for (const key of [['patient',detail.patient_id],['demoPatient',detail.patient_id],['queue'],['executive']]) {
        qc.invalidateQueries({queryKey:key});
      }
    },
    onError: (error:Error) => {
      const deliveryErrors: Record<string,string> = {
        ADMIN_REQUIRED:'Откройте доступ к отправке и повторите одобрение.',
        NO_CHANNEL:'Подключите напоминания в Telegram-боте и повторите одобрение.',
        NO_CONSENT:'Сохраните полученные согласия пациента в разделе контактов.',
        TELEGRAM_PHONE_REQUIRED:'Сохраните подтверждённый номер пациента.',
        TELEGRAM_POLICY_REQUIRED:'Укажите действующую политику обработки данных в настройках клиники.',
        TELEGRAM_APPROVAL_UNAVAILABLE:'Отправка через Telegram пока недоступна.',
        FREQUENCY_CAP:'Интервал между напоминаниями для этого пациента ещё не истёк.',
        CONFIGURE_CTA:'Укажите ссылку для записи в настройках клиники.',
      };
      if (deliveryErrors[error.message]) {
        setShowDelivery(true);
        setNotice(deliveryErrors[error.message]);
        return;
      }
      setNotice(error.message.includes('STOP_WORDS_DETECTED') ? 'Проверьте формулировки: текст содержит недопустимое выражение.' :
        error.message.includes('INVALID_TEXT_LENGTH') ? 'Сократите текст до 600 символов с учётом ссылки записи.' :
        error.message.includes('ONLY_DRAFT_CAN_BE_EDITED') ? 'Статус письма изменился. Редактировать можно только черновик.' : 'Не удалось выполнить действие. Повторите попытку.');
      qc.invalidateQueries({queryKey:['patient',detail.patient_id]});
    }
  });
  const locked=update.isPending;
  const footer = 'Записаться онлайн: ' + detail.booking_url;
  const userText = body.trim().replace(/^Записаться онлайн: https?:\/\/\S+[ \t]*$/gm, '').split(detail.booking_url).join('').trim();
  const bodyLength = userText ? Array.from(userText + '\n' + footer).length : 0;
  const invalid = bodyLength === 0 || bodyLength > 600;
  const patientName = detail.first_name?.trim();
  const assistantTone = (TONES.some(item=>item.id === tone) ? tone : 'care_neutral') as DraftContext['tone'];
  const assistantTrigger = editable ? draft.trigger_code ?? detail.trigger_code : detail.trigger_code;
  const applyAssistant = useCallback((masked:string) => {
    if (locked) return false;
    const personalized = patientName ? masked.replace(/\[ИМЯ\]/g, ()=>patientName)
      : masked.replace(/,\s*\[ИМЯ\]/g,'').replace(/\[ИМЯ\]/g,'');
    const proposed = personalized.trim() + '\n' + footer;
    if (Array.from(proposed).length > 600) return false;
    setUndo({key:editKey,before:body,after:proposed});
    edits.set(editKey, proposed);
    refresh(value=>value+1);
    setNotice('Вариант вставлен. Проверьте текст перед одобрением.');
    showCard();
    requestAnimationFrame(()=>editorField.current?.focus());
    return true;
  }, [locked, patientName, footer, editKey, body, edits, showCard]);
  useEffect(() => {
    onAssistantEditor(locked ? null : {
      key:editKey, text:body, draft:{tone:assistantTone,trigger:assistantTrigger}, apply:applyAssistant,
    });
    return () => onAssistantEditor(null);
  }, [onAssistantEditor, locked, editKey, body, assistantTone, assistantTrigger, applyAssistant]);
  const llmReason = draft?.llm_reason ? llmReasons[draft.llm_reason] : undefined;
  return <section className="queue-letter">
    <div className="queue-title"><h3>Напоминание</h3><span className={'q-status '+(draft?.status || '')}>{draft?MESSAGE_STATUS[draft.status]:'Без письма'}</span></div>
    <div className="q-tone"><label>Тон письма <select value={tone} disabled={locked} onChange={e=>setTone(e.target.value)}>{TONES.map(t=><option key={t.id} value={t.id}>{t.label}</option>)}</select></label>
    {draft?.llm_provider && <small>
      {draft.llm_provider==='template'?'По шаблону':draft.llm_provider==='gigachat'?'Сгенерировано GigaChat':'Локальная модель'}
      {llmReason && ' · ' + llmReason}
    </small>}</div>
    <textarea ref={editorField} aria-label="Текст напоминания" rows={5} readOnly={locked} value={body}
      placeholder="Напишите напоминание или подготовьте черновик"
      onChange={e=>{edits.set(editKey,e.target.value);refresh(n=>n+1);setNotice('');setUndo(null);}}/>
    <div className="q-count">
      <small>{dirty?'Есть несохранённые правки':draft && !editable?'Правки создадут новое письмо':'Можно отредактировать перед одобрением'}</small>
      <small>{bodyLength} / 600</small>
    </div>
    <div className="q-buttons">
      <button type="button" disabled={locked} onClick={openAssistant}>Помощь с текстом</button>
      {undo?.key === editKey && undo.after === body && <button type="button" disabled={locked} onClick={()=>{
        edits.set(editKey,undo.before);setUndo(null);refresh(n=>n+1);setNotice('Прежний текст восстановлен.');
      }}>Вернуть прежний текст</button>}
      {canApprove && <button type="button" className="q-primary" disabled={locked || invalid} onClick={()=>update.mutate('approve')}>{telegramApproval?'Одобрить и отправить в Telegram':'Одобрить напоминание'}</button>}
      {canApprove && !detail.is_demo && !detail.test_telegram_available &&
        <button type="button" disabled={locked || invalid} onClick={()=>update.mutate('approve-only')}>Только одобрить</button>}
      {draft && <button type="button" onClick={async()=>{try {await navigator.clipboard.writeText(draft.body_text);setNotice('Сохранённый текст скопирован.');} catch {setNotice('Не удалось скопировать. Выделите текст напоминания.');}}}>Скопировать текст</button>}
      <button type="button" className={!draft?'q-primary':''} disabled={locked || !!dirty} onClick={()=>update.mutate('generate')}>{!draft?'Подготовить черновик':editable?'Обновить черновик':'Подготовить новое письмо'}</button>
    </div>
    <div role="status" className="q-notice">{locked?'Сохраняем изменения…':notice}</div>
    <details className="q-delivery" open={showDelivery} onToggle={e=>setShowDelivery(e.currentTarget.open)}>
      <summary>Отправка и каналы связи</summary>
      <CommunicationDesk key={detail.patient_id} pid={detail.patient_id} mid={draft?.message_id} status={draft?.status} onPreview={onPreview}/>
    </details>
  </section>;
}

export const QueueAndLetters: React.FC<{
  onPreview:(patientId:number)=>void; segment:string; draftsRequest:number; clearSegment:()=>void;
  journey?:Journey; transition?:ServiceTransition; edits:Map<number,string>;
  onAssistantEditor:(editor:AssistantEditor|null)=>void; openAssistant:()=>void;
}> = ({onPreview,segment,clearSegment,journey,transition,draftsRequest,edits,onAssistantEditor,openAssistant}) => {
  const [trigger,setTrigger]=useState('');
  const [sort,setSort]=useState<QueueSort>(()=>{
    const value = new URLSearchParams(window.location.search).get('queueSort');
    return value === 'risk_high' || value === 'last_visit' ? value : 'priority';
  });
  const [horizon,setHorizon]=useState<QueueHorizon>(()=>{
    const value = Number(new URLSearchParams(window.location.search).get('horizon'));
    return value === 30 ? 30 : 90;
  });
  const [search,setSearch]=useState('');
  const [page,setPage]=useState(0);
  const [onlyDrafts,setOnlyDrafts]=useState(draftsRequest > 0);
  const [selected,setSelected]=useState<number|null>(()=>{
    const id = Number(new URLSearchParams(window.location.search).get('patient'));
    return Number.isSafeInteger(id) && id > 0 ? id : null;
  });
  useEffect(()=>{
    const url = new URL(window.location.pathname + window.location.search + window.location.hash, window.location.origin);
    url.searchParams.set('queueSort',sort);
    url.searchParams.set('horizon',String(horizon));
    if (selected !== null) url.searchParams.set('patient',String(selected));
    window.history.replaceState(window.history.state,'',url);
  },[horizon,sort,selected]);
  const [mobileCard,setMobileCard]=useState(false);
  const showCard = useCallback(()=>setMobileCard(true),[]);
  const queue=useQuery({
    queryKey:['queue',trigger,segment,sort,horizon,search,page,journey,transition,onlyDrafts],
    placeholderData: keepPreviousData,
    queryFn:()=>api.getQueue({draftsOnly:onlyDrafts,trigger,segment,sort,horizon,search,journey,transition,limit:PAGE_SIZE,offset:page*PAGE_SIZE})
  });
  const items=queue.data?.items || [];
  const first = items[0]?.patient_id ?? null;
  useEffect(() => { if (first != null) setSelected(id => id ?? first); }, [first]);
  useEffect(() => { if (draftsRequest) {setOnlyDrafts(true);setPage(0);} }, [draftsRequest]);
  useEffect(() => { setPage(0); }, [segment, journey, transition]);
  const pid=selected ?? first;
  const patient=useQuery({queryKey:['patient',pid],queryFn:()=>api.getPatient(pid!),enabled:pid!==null});
  const detail=patient.data;
  const selectedRow=items.find(row=>row.patient_id===pid);
  const returnTarget=React.useRef<HTMLButtonElement>(null);
  function backToList(){
    setMobileCard(false);
    requestAnimationFrame(()=>{
      const button=returnTarget.current;
      if(button){button.focus({preventScroll:true});button.scrollIntoView({block:'center'});}
    });
  }
  const activeFilter=journey?routes[journey]:transition?transition.antecedent+' → '+transition.consequent:segment;
  function showPage(n:number){setPage(n);setMobileCard(false);}
  function choose(id:number){
    setSelected(id);setMobileCard(true);
  }
  useEffect(()=>{
    if(page>0 && queue.data && !queue.isPlaceholderData && !queue.data.items.length) showPage(page-1);
  },[page,queue.data,queue.isPlaceholderData]);
  function clear(){setTrigger('');setSearch('');setOnlyDrafts(false);showPage(0);if(activeFilter)clearSegment();}
  return <div className={'ex queue-page '+(mobileCard?'q-card-open':'')}>
    <header className="ex-heading"><div><h1>Очередь и письма</h1><p>{queue.data?.cutoff?'Визиты по '+calendarDate(queue.data.cutoff):'Рабочее место администратора'}</p></div></header>
    <div className="q-work"><section className="ex-panel q-list">
      <div className="queue-title"><h2>Очередь пациентов</h2></div>
      <div className="breakdown-tabs"><button type="button" aria-pressed={!onlyDrafts} onClick={()=>{setOnlyDrafts(false);showPage(0);}}>Все пациенты</button><button type="button" aria-pressed={onlyDrafts} onClick={()=>{setOnlyDrafts(true);showPage(0);}}>Черновики</button></div>
      <div className="q-filters"><label>Поиск пациента<input type="search" maxLength={80} placeholder="Имя или номер" value={search} onChange={e=>{setSearch(e.target.value);showPage(0);}}/></label>
      <label>Повод для связи<select value={trigger} onChange={e=>{setTrigger(e.target.value);showPage(0);}}><option value="">Все поводы</option>{Object.entries(TRIGGERS).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
      <label>Порядок очереди<select value={sort} onChange={e=>{setSort(e.target.value as QueueSort);showPage(0);}}><option value="priority">По приоритету</option><option value="risk_high">По убыванию риска ухода</option><option value="last_visit">Сначала давние визиты</option></select></label><label>Горизонт прогноза<select value={horizon} onChange={e=>{setHorizon(e.target.value === '30' ? 30 : 90);showPage(0);}}>{[30,90].map(d=><option key={d} value={d}>{d} дней</option>)}</select></label></div>
      {activeFilter && <button type="button" className="q-filter-chip" onClick={clearSegment} aria-label={'Снять фильтр '+activeFilter}>{activeFilter} ×</button>}
      <div className="q-list-meta" role="status">{queue.isError?'Очередь недоступна':queue.isPending||queue.isPlaceholderData?'Загрузка очереди…':items.length?'Показаны '+(page*PAGE_SIZE+1)+'–'+(page*PAGE_SIZE+items.length):'Пациенты не найдены'}{(trigger||search||onlyDrafts||activeFilter) && <button type="button" className="ex-link" onClick={clear}>Сбросить фильтры</button>}</div>
      {queue.isError && <button type="button" className="ex-action" onClick={()=>queue.refetch()}>Повторить загрузку</button>}
      <div className="q-people">{items.map(p=><button type="button" className="queue-person" ref={pid===p.patient_id?returnTarget:null} key={p.patient_id} aria-pressed={pid===p.patient_id} onClick={()=>choose(p.patient_id)}>
        <span className="queue-title"><b>{p.display_name} <small>#{p.patient_id}</small></b><span className={'q-status '+(p.message_status || '')}>{p.message_status?MESSAGE_STATUS[p.message_status]:'Без письма'}</span>{!queue.isPlaceholderData && <RiskBadge value={p.churn_prob} horizon={horizon}/>}</span>
        <span className="q-reason">{p.trigger_code?(TRIGGERS[p.trigger_code] || p.trigger_reason):p.business_segment || 'Без повода для связи'}</span>
        <span className="q-row-meta">{p.visit_verdict_90d} · 90 дней</span>
        <span className="q-row-meta">Под риском за 90 дней · {fmtRub(p.value_at_risk_rub)}</span>
      </button>)}</div>
      {(page>0 || queue.data?.has_more) && <nav className="queue-pagination" aria-label="Страницы очереди"><button type="button" disabled={queue.isPlaceholderData||!page} onClick={()=>showPage(page-1)}>Назад</button><span>Страница {page+1}</span><button type="button" disabled={queue.isPlaceholderData||!queue.data?.has_more} onClick={()=>showPage(page+1)}>Далее</button></nav>}
    </section>
    <section className="ex-panel q-card"><button type="button" className="ex-link q-back" onClick={backToList}>К очереди пациентов</button>
      {!detail ? <div role="status">{patient.isError?<><p>Не удалось загрузить карточку.</p><button type="button" className="ex-link" onClick={()=>patient.refetch()}>Повторить загрузку</button></>:pid?'Загрузка карточки…':'Выберите пациента в очереди.'}</div> :
      <div className="q-sections" key={detail.patient_id}><header className="queue-title"><div><h2>{detail.first_name || 'Пациент'} <small>#{detail.patient_id}</small></h2>{detail.business_segment && <p>{detail.business_segment}</p>}</div><RiskBadge value={horizon===30 ? detail.churn_prob_30d : detail.churn_prob} horizon={horizon} expanded/>{detail.is_demo && <button type="button" className="ex-action" onClick={()=>onPreview(detail.patient_id)}>Глазами пациента</button>}</header>
            <div className="queue-next">
              <h4 className="font-semibold">Следующий шаг</h4>
              <p>{detail.next_action}</p>
              {selectedRow?.channels && <small className="q-channel">Каналы по карточке: {selectedRow?.channels?.map(c=>CHANNEL_NAMES[c]).filter(Boolean).join(', ') || 'не указаны'}</small>}
              {detail.care_timeline && (
                <div className="care-timeline">
                  <h4>Срок следующего этапа</h4>
                  <div>
                    <span>Отсчёт с {calendarDate(detail.care_timeline.since)}</span>
                    <span>Прошло <strong>{detail.care_timeline.elapsed_days} дн.</strong> · ориентир {detail.care_timeline.norm_days} дн.</span>
                  </div>
                </div>
              )}
            </div>

<LetterEditor key={detail.patient_id} detail={detail} edits={edits} onAssistantEditor={onAssistantEditor}
  openAssistant={openAssistant} showCard={showCard} onPreview={detail.is_demo ? ()=>onPreview(detail.patient_id) : undefined}/>
            <details className="queue-fold">
              <summary>Прогноз платного визита</summary>
              <p className="text-sm text-slate-600">{detail.visit_outlook.explanation}</p>
              <dl className="divide-y divide-slate-200 rounded-lg border border-slate-200">
                {detail.visit_outlook.horizons.map(({ days, verdict, reason }) => (
                  <div key={days} className="grid gap-1 px-3 py-2.5 text-sm sm:grid-cols-[5rem_1fr]">
                    <dt className="text-slate-600">{days} дней</dt>
                    <dd>
                      <p className="font-semibold text-ilfa-navy">{verdict}</p>
                      {reason && <p className="mt-0.5 text-slate-600">{reason}</p>}
                    </dd>
                  </div>
                ))}
              </dl>
              {detail.visit_outlook.as_of && (
                <p className="text-xs text-slate-500">Оценка на {calendarDate(detail.visit_outlook.as_of)}</p>
              )}
              <dl className="grid grid-cols-2 gap-3 text-sm">
                <div><dt>Расходы при возвращении за 90 дней</dt><dd className="font-semibold">{fmtRub(detail.expected_spend_90d)}</dd></div>
                <div><dt>Сумма под риском за 90 дней</dt><dd className="font-semibold">{fmtRub(detail.value_at_risk_rub)}</dd></div>
              </dl>
            </details>

            <details className="queue-fold">
              <summary>Рекомендации по услугам · {detail.service_recommendations.length}</summary>
              <ul className="space-y-2 text-sm">
                {detail.service_recommendations.map((service) => (
                  <li key={service.name} className="rounded-lg border border-slate-200 p-3">
                    <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
                      <span className="font-semibold text-ilfa-navy">{service.name}</span>
                      <span className="font-semibold text-ilfa-teal">
                        {service.price.rub == null ? 'Стоимость уточнить' : `Ориентир ${fmtRub(service.price.rub)}`}
                      </span>
                    </div>
                    <p className="mt-1">{service.reason}</p>
                    {service.price.rub != null && (
                      <p className="mt-1 text-xs text-slate-600">
                        {PRICE_SOURCE[service.price.source]}
                        {service.price.samples > 0 && ` · ${service.price_group} · позиций: ${service.price.samples}`}
                      </p>
                    )}
                  </li>
                ))}
              </ul>

            </details>

            <details className="queue-fold">
              <summary>Последние визиты · {detail.visit_history.length}</summary>
              {detail.visit_history.length === 0 && <p className="text-sm text-slate-500">История пока пуста.</p>}
              <ul className="max-h-48 space-y-1.5 overflow-y-auto text-sm">
                {detail.visit_history.map((visit) => (
                  <li key={visit.visit_id} className="flex justify-between gap-3 rounded bg-slate-50 px-3 py-2">
                    <span>
                      <time dateTime={visit.visit_date} className="font-semibold">{calendarDate(visit.visit_date)}</time>{' '}
                      {visit.services_count === 0 ? 'Без услуг' : [...new Set(visit.services.map((service) => service.category))].join(', ')}
                    </span>
                    <span className="shrink-0">{fmtRub(visit.total_visit_sum)}</span>
                  </li>
                ))}
              </ul>
            </details>

    </div>}</section></div></div>;
};
