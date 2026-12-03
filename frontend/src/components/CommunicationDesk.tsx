import React,{useEffect,useState} from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Settings2, X } from 'lucide-react';
import type { MessageDraft } from '../api/types';
import { clinicLink } from '../api/clinicLinks';
let token='';
let clinicReady=false;
class ClinicFieldError extends Error {
 constructor(readonly field: string, message: string) { super(message); }
}
async function call(path:string,method='GET',data?:unknown,accessToken=token){
 const file=data instanceof FormData;
 const res=await fetch((import.meta.env.VITE_API_URL||'/api')+path,{method,headers:{Authorization:'Bearer '+accessToken,...(file?{}:{'Content-Type':'application/json'})},body:file?data:JSON.stringify(data)});
 if(!res.ok){
   const {detail}=await res.json().catch(()=>({}));
   if(typeof detail?.field==='string' && typeof detail.message==='string') throw new ClinicFieldError(detail.field,detail.message);
   throw Error(typeof detail==='string'?detail:'Ошибка '+res.status);
 }
 return res.json();
}
export async function approveTelegramReminder(mid:number, body:string): Promise<MessageDraft> {
 return call('/messages/'+mid+'/approve-telegram','POST',{body_text:body});
}

function ClinicAccess({buttonLabel}:{buttonLabel:string}){
 const [key,setKey]=useState(''),[error,setError]=useState(''),[pending,setPending]=useState(false);
 async function unlock(event:React.FormEvent<HTMLFormElement>){
   event.preventDefault();
   setPending(true);
   setError('');
   try{
     await call('/settings/clinic','GET',undefined,key.trim());
     token=key.trim();
     clinicReady=true;
     setKey('');
     window.dispatchEvent(new Event('clinic-login'));
   }catch(error){
     setError(error instanceof Error && error.message==='ADMIN_REQUIRED'
       ? 'Проверьте ключ администратора.'
       : 'Не удалось открыть доступ. Повторите попытку.');
   }finally{
     setPending(false);
   }
 }
 return <form className="flex flex-wrap items-end gap-2" onSubmit={unlock}>
   <label className="grid gap-1 text-xs">Ключ администратора
     <input type="password" autoComplete="off" className="rounded border px-2 py-1" value={key} onChange={e=>setKey(e.target.value)}/>
   </label>
   <button type="submit" disabled={!key.trim()||pending} className="rounded border px-2 py-1 text-xs disabled:opacity-50">{buttonLabel}</button>
   {error&&<span role="alert" className="text-xs text-red-700">{error}</span>}
 </form>;
}

export function ClinicSettings(){
 const dialog=React.useRef<HTMLDialogElement>(null);
 const [s,set]=useState<Record<string,any>>({}),[notice,n]=useState('');
 const [fieldError,setFieldError]=useState<ClinicFieldError>();
 const run=async(fn:()=>Promise<unknown>)=>{try{await fn()}catch(e){
   if(e instanceof ClinicFieldError){setFieldError(e);n('Проверьте выделенное поле.');}
   else n('Не удалось выполнить действие. Повторите попытку.');
 }};
 useEffect(()=>{
   const load=()=>{if(clinicReady)void call('/settings/clinic').then(set).catch(()=>n('Не удалось загрузить настройки.'));};
   load();
   window.addEventListener('clinic-login',load);
   return ()=>window.removeEventListener('clinic-login',load);
 },[]);
 return <><button type="button" className="settings-open" aria-label="Настройки клиники" onClick={()=>dialog.current?.showModal()}><Settings2 size={17}/><span>Настройки клиники</span></button>
 <dialog ref={dialog} aria-labelledby="settings-title" className="settings-dialog"><div className="dialog-heading"><h2 id="settings-title">Настройки клиники</h2><button type="button" aria-label="Закрыть настройки" onClick={()=>dialog.current?.close()}><X size={20}/></button></div>
 {!s.singleton&&<ClinicAccess buttonLabel="Открыть настройки"/>}
 {s.singleton&&<div>{Object.entries({clinic_name:'Клиника',booking_url:'Ссылка записи',telegram_channel_url:'Telegram-канал (необязательно)',clinic_phone:'Телефон клиники',clinic_address:'Адрес клиники',support_contact:'Контакт поддержки',privacy_policy_url:'Политика обработки данных',quiet_start_hour:'Начало тихих часов',quiet_end_hour:'Конец тихих часов',freq_cap_days:'Интервал, дней'}).map(([field,label])=>{
   const error=fieldError?.field===field ? fieldError.message : undefined;
   return <label className="block" key={field}>{label} <input value={s[field]??''}
     aria-invalid={Boolean(error)} aria-describedby={error?'settings-error-'+field:undefined}
     onChange={e=>{set({...s,[field]:e.target.value});if(error)setFieldError(undefined);n('');}}/>
     {error && <small id={'settings-error-'+field} className="settings-field-error">{error}</small>}
   </label>;
 })}
 <button type="button" onClick={()=>run(async()=>{setFieldError(undefined);n('');const {singleton,sandbox,updated_at,...v}=s;await call('/settings/clinic','PUT',v);n('Сохранено');window.dispatchEvent(new Event('clinic-login'))})}>Сохранить настройки</button>
 <label className="block">Импорт CSV / XLSX <input type="file" accept=".csv,.xlsx" onChange={e=>{const f=e.target.files?.[0];if(f)run(async()=>{const data=new FormData();data.append('file',f);const r=await call('/patients/contacts/import','POST',data);n('Обновлено '+r.updated+' · пропущено '+r.skipped+' · ошибок '+r.errors)})}}/></label></div>}
 <small role="status">{notice}</small></dialog></>
}
export function CommunicationDesk({pid,mid,status,onPreview}:{pid:number,mid?:number,status?:string,onPreview?:()=>void}){
 const qc=useQueryClient();
 const [c,set]=useState<Record<string,any>>({}),[s,settings]=useState<Record<string,any>>({});
 const [deliveryHistory,history]=useState<{mid:number,rows:any[]}>();
 const rows=deliveryHistory && deliveryHistory.mid===mid
   ? deliveryHistory.rows.filter(row=>row.channel==='telegram') : [];
 const sent=rows.some(row=>row.status==='SENT');
 const [notice,n]=useState(''),[sending,setSending]=useState(false);
 async function load(){
   if(!clinicReady){set({});settings({});history(undefined);return}
   try {
     const [a,b]=await Promise.all([call('/patients/'+pid+'/contacts'),call('/settings/clinic')]);
     set(a);settings(b);
     if(mid) history({mid,rows:await call('/messages/'+mid+'/deliveries')});
   } catch(e) { n(String(e)); }
 }
 useEffect(()=>{load();window.addEventListener('clinic-login',load);return ()=>window.removeEventListener('clinic-login',load)},[pid,mid,status]);
 useEffect(()=>{
   if(!mid||!s.singleton)return;
   let cancelled=false;
   const id=setInterval(async ()=>{
     try {
       const rows=await call('/messages/'+mid+'/deliveries');
       if(!cancelled)history({mid,rows});
     } catch { /* Retry on the next poll. */ }
   },5000);
   return()=>{cancelled=true;clearInterval(id)};
 },[mid,s.singleton]);
 useEffect(()=>{
   if(sent&&status==='APPROVED')void qc.invalidateQueries({queryKey:['patient',pid]});
 },[mid,pid,qc,sent,status]);
 useEffect(()=>{
   if (!s.singleton || !c.telegram_bot_username) return;
   let cancelled=false;
   async function refreshTelegram(){
     try {
       const result=await call('/patients/'+pid+'/telegram');
       if (!cancelled) set(current=>({...current,telegram_status:result.status}));
     } catch { /* Keep the last known status on a transient error. */ }
   }
   const timer=setInterval(refreshTelegram,4000);
   return ()=>{cancelled=true;clearInterval(timer);};
 },[pid,s.singleton,c.telegram_bot_username]);
 const keys=['phone','consent_pdn','consent_marketing','opt_out_channels','quiet_hours_tz'];
 if(!s.singleton)return <div className="space-y-2 text-xs text-slate-600">
   <p>Откройте доступ, чтобы посмотреть контакты пациента и отправить напоминание.</p>
   <ClinicAccess buttonLabel="Открыть доступ к отправке"/>
 </div>;
 const bookingUrl=clinicLink(s.booking_url);
 const telegramUrl=clinicLink(s.telegram_channel_url);
 const deliveryStatus:Record<string,string>={
   QUEUED:'В очереди',PROCESSING:'Отправляется',SENT:'Отправлено',SIMULATED:'Имитация отправки',
   FAILED:'Не отправлено',UNCONFIGURED:'Канал не настроен',BLOCKED:'Бот заблокирован',
   UNCERTAIN:'Результат отправки неизвестен',DELIVERED:'Доставлено',READ:'Прочитано',CLICKED:'Ссылка открыта',
 };
 const telegramStatus: Record<string,string> = {
   NOT_LINKED:'Не подключён', ACTIVE:'Подключён', UNSUBSCRIBED:'Пациент отключил напоминания', BLOCKED:'Бот заблокирован',
 };
 const telegramBot = typeof c.telegram_bot_username==='string' && /^[A-Za-z][A-Za-z0-9_]{4,31}$/.test(c.telegram_bot_username)
   ? c.telegram_bot_username : null;
 const telegramDelivery = rows.find(row=>!row.is_dry_run);
 const telegramRetryable = !telegramDelivery || ['FAILED','BLOCKED','UNCONFIGURED','RETRY'].includes(telegramDelivery.status);
 const errors:Record<string,string>={
   NO_CONSENT:'Перед отправкой сохраните согласия в разделе «Контакты и каналы связи».',
   NO_CHANNEL:'Этот канал недоступен для пациента. Проверьте контакты и отказы.',
   TELEGRAM_PHONE_REQUIRED:'Сохраните подтверждённый номер пациента.',
   TELEGRAM_POLICY_REQUIRED:'Укажите действующую политику обработки данных в настройках клиники.',
   TELEGRAM_APPROVAL_UNAVAILABLE:'Отправка через Telegram пока недоступна.',
   FREQUENCY_CAP:'Интервал между напоминаниями ещё не истёк.',
   CONFIGURE_CTA:'Укажите ссылку для записи в настройках клиники.',
   DELIVERY_ALREADY_EXISTS:'Это напоминание уже отправлено или стоит в очереди.',
 };
 async function send(){
   if(!mid)return;
   setSending(true);
   n('');
   try{
     await approveTelegramReminder(mid, '');
     await load();
     n('Напоминание поставлено в очередь.');
   }catch(e){n(e instanceof Error ? errors[e.message]||e.message : 'Не удалось отправить напоминание.')}
   finally{setSending(false)}
 }
 return <section className="rounded-xl border bg-white p-4">
 {telegramBot && <div className="mb-4 space-y-2 rounded-lg bg-stone-50 p-3 text-sm">
   <div className="flex flex-wrap items-center justify-between gap-2">
     <p><strong>Telegram</strong> · {telegramStatus[c.telegram_status]??telegramStatus.NOT_LINKED}</p>
     <a className="font-semibold text-ilfa-teal underline" href={'https://t.me/'+telegramBot}
       target="_blank" rel="noreferrer">Открыть бота</a>
   </div>
   {c.telegram_status!=='ACTIVE' && <p className="text-xs text-stone-600">
     В боте нажмите «Поделиться телефоном», затем «Подключить напоминания».
   </p>}
   {status==='APPROVED' && mid && telegramRetryable &&
     <button type="button" disabled={sending||c.telegram_status!=='ACTIVE'}
       onClick={()=>void send()}>{telegramDelivery?'Повторить отправку':'Отправить напоминание'}</button>}
 </div>}
 <details>
 <summary className="cursor-pointer font-semibold">Контакты и каналы связи</summary>
 <div className="mt-3 space-y-4">
   {c.patient && <div className="rounded-lg bg-stone-50 px-3 py-2">
     <p className="font-semibold">{c.patient.name}</p>
     {c.patient.birth_date && <p className="text-xs text-stone-600">Дата рождения · {c.patient.birth_date.split('-').reverse().join('.')}</p>}
   </div>}
   <div className="grid gap-3 sm:grid-cols-2">
     <label className="grid gap-1 text-sm">Телефон
       <input className="w-full" type="tel" value={c.phone??''} placeholder={c.patient?.imported_phone??'Не указан'}
         onChange={e=>set({...c,phone:e.target.value||null})}/>
       {c.patient?.imported_phone && !c.phone && <span className="text-xs text-stone-600">Из базы визитов. Проверьте номер перед сохранением.</span>}
     </label>
     <label className="grid gap-1 text-sm">Часовой пояс
       <input className="w-full" value={c.quiet_hours_tz??''} onChange={e=>set({...c,quiet_hours_tz:e.target.value})}/>
     </label>
   </div>
   <div className="grid gap-3 sm:grid-cols-2">
     <fieldset className="space-y-1 text-sm"><legend className="mb-1 font-semibold">Согласия</legend>
       <label className="flex items-start gap-2"><input type="checkbox" checked={!!c.consent_pdn}
         onChange={e=>set({...c,consent_pdn:e.target.checked})}/> На обработку данных</label>
       <label className="flex items-start gap-2"><input type="checkbox" checked={!!c.consent_marketing}
         onChange={e=>set({...c,consent_marketing:e.target.checked})}/> На напоминания</label>
     </fieldset>
     <label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={(c.opt_out_channels??[]).includes('telegram')}
       onChange={e=>set({...c,opt_out_channels:e.target.checked?['telegram']:[]})}/>
       Отключить напоминания в Telegram
     </label>
   </div>
   <button type="button" onClick={async()=>{try{await call('/patients/'+pid+'/contacts','PATCH',Object.fromEntries(keys.filter(k=>k in c).map(k=>[k,c[k]])));await load();n('Контакты сохранены')}catch(e){n(String(e))}}}>Сохранить контакты</button>
 </div>
 </details>
 <div className="mt-2 space-y-1 text-sm">
   <p className="font-semibold">Ссылки для пациента</p>
   <div className="flex flex-wrap gap-x-4 gap-y-1">
     {bookingUrl
       ? <a className="font-semibold text-ilfa-teal underline" href={bookingUrl} target="_blank" rel="noreferrer">Онлайн-запись клиники</a>
       : <span className="text-slate-600">Онлайн-запись не настроена</span>}
     {telegramUrl
       ? <a className="font-semibold text-ilfa-teal underline" href={telegramUrl} target="_blank" rel="noreferrer">Telegram-канал клиники</a>
       : <span className="text-slate-600">Telegram-канал не настроен</span>}
   </div>
   {(!bookingUrl||!telegramUrl)&&<p className="text-xs text-slate-600">Добавьте адреса в настройках клиники.</p>}
   {onPreview&&!bookingUrl&&<button type="button" className="ex-link" onClick={onPreview}>Открыть демо-запись</button>}
 </div>
 {status==='DRAFT'&&<p className="text-xs text-slate-600">Одобрите текст, чтобы подготовить напоминание для Telegram.</p>}
 {status==='APPROVED'&&!telegramBot&&<p className="mt-2 text-xs text-slate-600">Доставка через Telegram пока недоступна для этой карточки.</p>}
 {rows.map(r=><div key={r.delivery_id}>
   Telegram · {deliveryStatus[r.status]||r.status}
   {r.clicked_at&&r.status!=='CLICKED'?' · Ссылка открыта':''}
   {r.error_code?' · '+(errors[r.error_code]||r.error_code):''}
 </div>)}
 <small role="status">{notice}</small></section>
}
