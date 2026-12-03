import csv,hashlib,hmac,io,json,os,re,uuid
from datetime import datetime,timezone
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from fastapi import APIRouter,Depends,Header,HTTPException,Request,UploadFile
from fastapi.responses import RedirectResponse,HTMLResponse
from pydantic import BaseModel,Field,ConfigDict,ValidationError
from psycopg.rows import dict_row
from psycopg import IntegrityError
from ..db import connect
from ..etl.classify import norm
from ..llm.generator import moderate_message
from ..messaging.router import CHANNELS,candidates,email_fingerprint,is_test_email_target,is_test_telegram_patient,quiet_until,telegram_live_enabled,telegram_notifications_only,telegram_test_build,test_recipients
from ..messaging.dispatcher import sandbox,limited
from ..messaging.renderer import booking_target,append_clinic_cta

def admin(authorization:str=Header(default='')):
    secret=os.getenv('MESSAGING_ADMIN_TOKEN','')
    if not secret or not hmac.compare_digest(authorization.encode(),('Bearer '+secret).encode()):
        raise HTTPException(403,'ADMIN_REQUIRED')

router=APIRouter(prefix='/api',dependencies=[Depends(admin)])
public=APIRouter()
Channel=Literal['auto','telegram','email','sms']
class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid')
class Contact(Strict):
    phone:str|None=None
    email:str|None=None
    id_telegram:int|None=Field(default=None,gt=0,le=2**63-1)
    max_contact:str|None=Field(default=None,pattern=r'^[0-9]{1,20}$')
    telegram_username:str|None=Field(default=None,max_length=64)
    preferred_channel:Channel='auto'
    consent_pdn:bool=False
    consent_marketing:bool=False
    tg_bot_started:bool=False
    max_status:Literal['ACTIVE','UNKNOWN','BLOCKED']='UNKNOWN'
    email_status:Literal['VALID','UNKNOWN','BOUNCED']='UNKNOWN'
    opt_out_channels:list[Literal['telegram','max','email','sms']]=[]
    quiet_hours_tz:str='Europe/Moscow'

def patch(cur,pid,data,source):
    if not cur.execute('SELECT 1 FROM patients WHERE patient_id=%s',(pid,)).fetchone():raise HTTPException(404,'PATIENT')
    fields=data.model_dump(exclude_unset=True)
    if any(v is None for k,v in fields.items() if k not in ('phone','email','id_telegram','max_contact')):raise ValueError()
    if fields.get('phone'):
        n=re.sub(r'[\s()+-]','',fields['phone'])
        if len(n)==11 and n[0] in '78':n=n[1:]
        if not re.fullmatch('[0-9]{10}',n):raise ValueError()
        fields['phone']='+7'+n
    if 'phone' in fields:fields['phone_hash']=hashlib.sha256(fields['phone'].encode()).hexdigest() if fields['phone'] else None
    if fields.get('email') and not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+',fields['email']):raise ValueError()
    if 'quiet_hours_tz' in fields:ZoneInfo(fields['quiet_hours_tz'])
    cur.execute('INSERT INTO patient_contacts_private(patient_id) VALUES(%s) ON CONFLICT DO NOTHING',(pid,))
    old=cur.execute('SELECT * FROM patient_contacts_private WHERE patient_id=%s FOR UPDATE',(pid,)).fetchone()
    if 'phone' in fields and fields['phone'] != old['phone']:
        if source == 'mis_csv' and (old['phone'] or old['phone_source']):
            fields.pop('phone')
            fields.pop('phone_hash')
        else:
            fields['phone_source'] = source
            fields['phone_verified_on'] = datetime.now(timezone.utc).date() if source == 'manual' and fields['phone'] else None
    for key,state,default in [('id_telegram','tg_bot_started',False),('max_contact','max_status','UNKNOWN'),('email','email_status','UNKNOWN')]:
        if key in fields and fields[key]!=old[key]:fields.setdefault(state,default)
    if 'id_telegram' in fields and fields['id_telegram'] != old['id_telegram']:
        fields.update(telegram_consent_given=False, telegram_status='NOT_LINKED',
                      telegram_consent_at=None, tg_bot_started=False)
    if 'opt_out_channels' in fields:
        legacy_opt_outs = [channel for channel in old['opt_out_channels'] if channel not in CHANNELS]
        fields['opt_out_channels'] = list(dict.fromkeys(legacy_opt_outs + fields['opt_out_channels']))
    if 'consent_pdn' in fields and fields['consent_pdn']!=old['consent_pdn']:
        fields['consent_pdn_at']=datetime.now(timezone.utc) if fields['consent_pdn'] else None
    fields['source']=source
    cur.execute('UPDATE patient_contacts_private SET '+','.join(k+'=%s' for k in fields)+',updated_at=now() WHERE patient_id=%s',(*fields.values(),pid))

@router.get('/patients/{pid}/contacts')
def contacts(pid:int):
    with connect() as db,db.cursor(row_factory=dict_row) as cur:
        row=cur.execute('SELECT * FROM patient_contacts_private WHERE patient_id=%s',(pid,)).fetchone() or Contact().model_dump()
        patient = cur.execute(
            "SELECT full_name_norm, birth_date, phone_norm, is_demo, identity_source FROM patients WHERE patient_id=%s",
            (pid,),
        ).fetchone()
        if not patient:
            raise HTTPException(404, 'PATIENT')
        row.pop('max_contact', None)
        row.pop('max_status', None)
        row.pop('email', None)
        row.pop('email_status', None)
        row['opt_out_channels'] = [channel for channel in row['opt_out_channels'] if channel in CHANNELS]
        if row['preferred_channel'] not in CHANNELS:
            row['preferred_channel'] = 'auto'
        row.pop('phone_hash',None)
        row.pop('phone_source',None)
        row.pop('phone_verified_on',None)
        if row.get('id_telegram') is not None:row['id_telegram']=str(row['id_telegram'])
        return dict(**row, patient={
                        'name': patient['full_name_norm'].title(),
                        'birth_date': patient['birth_date'],
                        'imported_phone': patient['phone_norm'] if not row['phone'] else None,
                    }, computed_next_channel=next(iter(candidates(row)),None),
                    telegram_bot_username=os.getenv('TG_BOT_USERNAME') if telegram_test_build() or not patient['is_demo'] else None,
                    test_telegram_available=is_test_telegram_patient(pid, patient['identity_source']))

@router.patch('/patients/{pid}/contacts')
def save(pid:int,data:Contact):
    try:
        with connect() as db,db.cursor(row_factory=dict_row) as cur:patch(cur,pid,data,'manual')
    except (ValueError,KeyError,IntegrityError):raise HTTPException(422,'INVALID_CONTACT') from None
    return {'ok':True}

@router.post('/patients/contacts/import')
async def import_contacts(file:UploadFile):
    raw=await file.read(8_000_001)
    if len(raw)>8_000_000:raise HTTPException(413,'FILE_SIZE')
    try:
        if (file.filename or '').lower().endswith('.xlsx'):
            from openpyxl import load_workbook
            book=load_workbook(io.BytesIO(raw),read_only=True,data_only=True)
            rows=iter(book.active.values)
            keys=next(rows)
            rows=(dict(zip(keys,r)) for r in rows)
        else:rows=csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))
        counts=dict(matched=0,updated=0,skipped=0,errors=0)
        with connect() as db,db.cursor(row_factory=dict_row) as cur:
            for r in rows:
                try:
                    with db.transaction():
                        pid=r.get('patient_id')
                        if not pid:
                            name=norm(r.get('full_name') or '')
                            matches=cur.execute('SELECT patient_id FROM patients WHERE full_name_norm=%s LIMIT 2',(name,)).fetchall()
                            if len(matches) != 1 or r.get('phone'):
                                counts['skipped']+=1
                                continue
                            pid=matches[0]['patient_id']
                        if not pid or not cur.execute('SELECT 1 FROM patients WHERE patient_id=%s',(int(pid),)).fetchone():
                            counts['skipped']+=1
                            continue
                        counts['matched']+=1
                        data=Contact(**{k:v for k,v in r.items() if k in Contact.model_fields and v not in (None,'')})
                        patch(cur,int(pid),data,'mis_csv')
                        counts['updated']+=1
                except (ValueError,KeyError,HTTPException,IntegrityError):counts['errors']+=1
        return counts
    except Exception:raise HTTPException(422,'INVALID_FILE') from None

class Clinic(Strict):
    model_config = ConfigDict(str_strip_whitespace=True)
    clinic_name: str = Field(min_length=1, max_length=100)
    booking_url: str = Field(min_length=1, max_length=400)
    telegram_channel_url: str | None = Field(default=None, max_length=400)
    clinic_phone: str | None = None
    clinic_address: str | None = None
    support_contact: str | None = Field(default=None, max_length=400)
    privacy_policy_url: str | None = Field(default=None, max_length=400)
    quiet_start_hour: int = Field(default=20, ge=0, le=23)
    quiet_end_hour: int = Field(default=9, ge=0, le=23)
    freq_cap_days: int = Field(default=14, ge=1, le=365)


def settings_error(field, code, message):
    return HTTPException(422, {"field": field, "code": code, "message": message})


def validate_settings_url(value, field):
    try:
        if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value) or "\\" in value:
            raise ValueError()
        url = urlsplit(value)
        _ = url.port
        if url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None:
            raise ValueError()
        return url
    except ValueError:
        raise settings_error(field, "HTTPS_REQUIRED", "Укажите корректную ссылку, начинающуюся с https://.") from None


@router.get('/settings/clinic')
def settings():
    with connect() as db,db.cursor(row_factory=dict_row) as cur:
        return dict(**cur.execute('SELECT * FROM clinic_settings').fetchone(),sandbox=sandbox())


@router.put('/settings/clinic')
def configure(payload: dict):
    try:
        data = Clinic.model_validate(payload)
    except ValidationError as err:
        error = err.errors()[0]
        field = error["loc"][0]
        if error["type"] in ("missing", "string_too_short") or payload.get(field) is None and field in ("booking_url", "clinic_name"):
            raise settings_error(field, "REQUIRED_FIELD", "Это поле обязательно для заполнения.") from None
        if field in ("quiet_start_hour", "quiet_end_hour", "freq_cap_days"):
            raise settings_error(field, "INVALID_RANGE", "Введите целое число: для часов от 0 до 23, для интервала от 1 до 365 дней.") from None
        raise settings_error(field, "INVALID_VALUE", "Проверьте формат и длину значения.") from None

    validate_settings_url(data.booking_url, "booking_url")
    if data.privacy_policy_url:
        validate_settings_url(data.privacy_policy_url, "privacy_policy_url")
    telegram = data.telegram_channel_url or None
    if telegram:
        if re.fullmatch(r"@[a-zA-Z0-9_]+", telegram):
            telegram = "https://t.me/" + telegram[1:]
        elif telegram.startswith("t.me/"):
            telegram = "https://" + telegram
        url = validate_settings_url(telegram, "telegram_channel_url")
        hosts = ("t.me", "example.invalid") if sandbox() else ("t.me",)
        if url.hostname not in hosts or not re.fullmatch(r"/[A-Za-z0-9_]+/?", url.path) or url.port not in (None, 443):
            raise settings_error("telegram_channel_url", "TELEGRAM_URL", "Укажите ссылку https://t.me/имя_канала или оставьте поле пустым.")

    fields = data.model_dump()
    for field in ("support_contact", "privacy_policy_url"):
        if field in data.model_fields_set:
            fields[field] = fields[field] or None
        else:
            fields.pop(field)
    fields["telegram_channel_url"] = telegram
    with connect() as db:
        db.execute('UPDATE clinic_settings SET '+','.join(k+'=%s' for k in fields)+',updated_at=now()',tuple(fields.values()))
    return {'ok':True}


class Send(Strict):
    channel:Literal['auto','telegram']='auto'
    dry_run:bool=True
    idempotency_key:uuid.UUID
    force_override:bool=False
    override_reason:str|None=Field(default=None,max_length=300)
    recipient_email:str|None=Field(default=None,max_length=254,pattern=r'^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$')
    confirm_recipient:bool=False

@router.post('/messages/{mid}/send')
def send(mid:int,req:Send):
    with connect() as db,db.cursor(row_factory=dict_row) as cur:
        return enqueue_send(cur, mid, req)


def enqueue_send(cur, mid: int, req: Send):
    m=cur.execute("""SELECT m.*, p.is_demo, p.identity_source FROM communications_cache m
        JOIN patients p USING (patient_id) WHERE m.msg_id=%s FOR UPDATE OF m""",(mid,)).fetchone()
    if not m:raise HTTPException(404,'MESSAGE')
    pid=m['patient_id']
    test_telegram = req.channel == 'telegram' and is_test_telegram_patient(pid, m['identity_source'])
    live_telegram = (req.channel == 'telegram' and not req.dry_run
                     and not m['is_demo'] and telegram_live_enabled())
    test_live = req.channel == 'email' and bool(test_recipients()) and not req.dry_run and not (test_telegram or live_telegram)
    dry = req.dry_run or (sandbox() and not (test_live or test_telegram or live_telegram))
    c=cur.execute('SELECT * FROM patient_contacts_private WHERE patient_id=%s FOR UPDATE',(pid,)).fetchone()
    s=cur.execute('SELECT * FROM clinic_settings').fetchone()
    notification_only = live_telegram and not test_telegram and telegram_notifications_only(c, s)
    recipient_hash = email_fingerprint(req.recipient_email)
    if req.recipient_email is not None:
        if req.channel != 'email':
            raise HTTPException(422, 'EMAIL_CHANNEL_REQUIRED')
        if sandbox() and not req.dry_run and not test_live:
            raise HTTPException(422, 'TEST_EMAIL_RECIPIENT_REQUIRED')
        if test_live and not is_test_email_target({'email': req.recipient_email}, m['is_demo']):
            raise HTTPException(422, 'TEST_EMAIL_RECIPIENT_REQUIRED')
    elif test_live and (req.channel != 'email' or not is_test_email_target(c, m['is_demo'])):
        raise HTTPException(422, 'TEST_EMAIL_RECIPIENT_REQUIRED')
    prior=cur.execute("""SELECT delivery_id,status,channel,recipient_email_hash FROM communication_deliveries WHERE msg_id=%s AND is_dry_run=%s AND channel='telegram'
        AND (idempotency_key=%s OR status IN ('QUEUED','PROCESSING','UNCERTAIN','MANUAL','SENT','SIMULATED','DELIVERED','READ','CLICKED')) ORDER BY created_at DESC LIMIT 1""",(mid,dry,req.idempotency_key)).fetchone()
    if prior:
        if req.channel == 'telegram' and prior['channel'] != 'telegram':
            raise HTTPException(409, 'DELIVERY_ALREADY_EXISTS')
        if recipient_hash and (prior['channel'] != 'email' or (
            prior['recipient_email_hash'] or email_fingerprint(c and c['email'])
        ) != recipient_hash):
            raise HTTPException(409, 'DELIVERY_ALREADY_EXISTS')
        return {'delivery_id': prior['delivery_id'], 'status': prior['status']}
    if m['status']!='APPROVED':raise HTTPException(409,'NOT_APPROVED')
    if not (test_telegram or notification_only) and (not c or not c['consent_pdn'] or not c['consent_marketing']
                              or set(c['opt_out_channels']) >= set(CHANNELS)):
        raise HTTPException(422,'NO_CONSENT')
    if recipient_hash and (recipient_hash != email_fingerprint(c['email']) or c['email_status'] != 'VALID'):
        if not req.confirm_recipient:
            raise HTTPException(422, 'CONFIRM_EMAIL')
        patch(cur, pid, Contact(email=req.recipient_email, email_status='VALID'), 'manual')
        c = dict(c, email=req.recipient_email, email_status='VALID')
    options=['telegram'] if notification_only else candidates(c,req.channel,test_telegram=test_telegram)
    if not options or (req.channel!='auto' and req.channel not in options):raise HTTPException(422,'NO_CHANNEL')
    if live_telegram and not test_telegram and not (c['phone'] and c['phone_verified_on']):
        raise HTTPException(422, 'TELEGRAM_PHONE_REQUIRED')
    if not (test_live or test_telegram or notification_only) and not s['booking_url']:raise HTTPException(422,'CONFIGURE_CTA')
    override=req.override_reason if req.force_override else None
    if req.force_override and (not override or not override.strip() or m['trigger_code'] not in ('IMPLANT_NO_CROWN','ENDO_FOLLOWUP')):raise HTTPException(422,'OVERRIDE_DENIED')
    if not test_telegram and not override and limited(cur,pid,s['freq_cap_days'],dry):raise HTTPException(422,'FREQUENCY_CAP')
    later=None if test_live or test_telegram else quiet_until(datetime.now(timezone.utc),c['quiet_hours_tz'],s['quiet_start_hour'],s['quiet_end_hour'])
    return cur.execute("""INSERT INTO communication_deliveries(msg_id,patient_id,channel,is_dry_run,idempotency_key,override_reason,next_retry_at,recipient_email_hash)
        VALUES(%s,%s,%s,%s,%s,%s,coalesce(%s,now()),%s) RETURNING delivery_id,status""",(mid,pid,options[0],dry,req.idempotency_key,override,later,recipient_hash)).fetchone()

class TelegramApproval(Strict):
    body_text: str = Field(max_length=600)


@router.post('/messages/{mid}/approve-telegram')
def approve_telegram(mid: int, req: TelegramApproval):
    try:
        with connect() as db, db.cursor() as cur:
            row = cur.execute(
                """SELECT p.patient_id, p.identity_source, p.is_demo, c.status, c.final_text, c.updated_at
                   FROM communications_cache c JOIN patients p USING (patient_id)
                   WHERE c.msg_id=%s FOR UPDATE OF c""", (mid,),
            ).fetchone()
            if not row:
                raise HTTPException(404, 'MESSAGE')
            patient_id, source, is_demo, status, body, updated_at = row
            if not is_test_telegram_patient(patient_id, source) and (is_demo or not telegram_live_enabled()):
                raise HTTPException(422, 'TELEGRAM_APPROVAL_UNAVAILABLE')
            if status == 'DRAFT':
                message = moderate_message(cur, mid, new_status='APPROVED', body_text=req.body_text)
            else:
                message = dict(message_id=mid, body_text=body, status=status, updated_at=updated_at)
            with db.cursor(row_factory=dict_row) as delivery_cur:
                delivery = enqueue_send(delivery_cur, mid, Send(
                    channel='telegram', dry_run=False, idempotency_key=uuid.uuid4(),
                ))
            return dict(message, delivery_status=delivery['status'])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get('/messages/{mid}/deliveries')
def history(mid:int):
    with connect() as db,db.cursor(row_factory=dict_row) as cur:
        return cur.execute('SELECT delivery_id,channel,status,sent_at,delivered_at,clicked_at,error_code,is_dry_run,next_retry_at FROM communication_deliveries WHERE msg_id=%s AND channel=\'telegram\' ORDER BY created_at DESC',(mid,)).fetchall()

@public.get('/r/{token}')
def redirect(token:uuid.UUID):
    with connect() as db,db.cursor(row_factory=dict_row) as cur:
        d=cur.execute("UPDATE communication_deliveries SET clicked_at=coalesce(clicked_at,now()),status=CASE WHEN status IN ('SENT','DELIVERED','READ') THEN 'CLICKED' ELSE status END WHERE tracking_uuid=%s RETURNING channel",(token,)).fetchone()
        if not d:raise HTTPException(404)
        url=cur.execute('SELECT booking_url FROM clinic_settings').fetchone()['booking_url']
        return RedirectResponse(booking_target(url,d['channel'],token),302,headers={'Referrer-Policy':'no-referrer'})

@public.get('/u/{token}',response_class=HTMLResponse)
def unsubscribe_form(token:uuid.UUID):
    return '<form method="post"><button>Отписаться от напоминаний по этому каналу</button></form>'

@public.post('/u/{token}')
def unsubscribe(token:uuid.UUID):
    with connect() as db:
        db.execute("""UPDATE patient_contacts_private c SET opt_out_channels=array_append(opt_out_channels,d.channel)
        FROM communication_deliveries d WHERE d.unsubscribe_token=%s AND c.patient_id=d.patient_id AND NOT d.is_dry_run AND NOT d.channel=ANY(opt_out_channels)""",(token,))
    return {'ok':True}

@public.post('/api/webhooks/{provider}')
async def webhook(provider:Literal['telegram','max'],request:Request):
    secret=os.getenv('WEBHOOK_SECRET_'+provider.upper())
    raw=await request.body()
    if not secret or not hmac.compare_digest(hmac.new(secret.encode(),raw,hashlib.sha256).hexdigest(),request.headers.get('X-Signature','')):
        raise HTTPException(403)
    try:
        x=json.loads(raw);state=x['status'];key=str(x['provider_id'])
        if state not in ('DELIVERED','READ','BOUNCED','OPTED_OUT'):raise ValueError()
    except (ValueError,KeyError,TypeError):raise HTTPException(422,'INVALID_EVENT') from None
    with connect() as db:
        d=db.execute("""UPDATE communication_deliveries SET status=%s, delivered_at=CASE WHEN %s IN ('READ','DELIVERED') THEN coalesce(delivered_at,now()) ELSE delivered_at END
          WHERE channel=%s AND provider_id=%s AND NOT is_dry_run AND status NOT IN ('OPTED_OUT','BOUNCED')
          AND NOT (%s='DELIVERED' AND status IN ('READ','CLICKED')) RETURNING patient_id,msg_id,idempotency_key,override_reason""",(state,state,provider,key,state)).fetchone()
        if d and state=='OPTED_OUT':db.execute('UPDATE patient_contacts_private SET opt_out_channels=array_append(opt_out_channels,%s) WHERE patient_id=%s AND NOT %s=ANY(opt_out_channels)',(provider,d[0],provider))
        if d and state=='BOUNCED' and provider=='email':
            with db.cursor(row_factory=dict_row) as cur:
                c=cur.execute("UPDATE patient_contacts_private SET email_status='BOUNCED' WHERE patient_id=%s RETURNING *",(d[0],)).fetchone()
                if 'sms' in candidates(c):
                    cur.execute("UPDATE communications_cache SET status='APPROVED' WHERE msg_id=%s AND status='SENT'",(d[1],))
                    cur.execute("UPDATE communication_deliveries SET sent_at=NULL WHERE msg_id=%s AND channel='email' AND provider_id=%s",(d[1],key))
                    cur.execute("INSERT INTO communication_deliveries(msg_id,patient_id,channel,is_dry_run,idempotency_key,override_reason) VALUES(%s,%s,'sms',false,%s,%s) ON CONFLICT DO NOTHING",(d[1],d[0],d[2],d[3]))
    return {'ok':True}


@router.get('/deliveries/{delivery_id}/manual')
def manual(delivery_id:uuid.UUID):
    with connect() as db,db.cursor(row_factory=dict_row) as cur:
        d=cur.execute("SELECT * FROM communication_deliveries WHERE delivery_id=%s AND status='MANUAL'",(delivery_id,)).fetchone()
        if not d:raise HTTPException(404)
        c=cur.execute('SELECT * FROM patient_contacts_private WHERE patient_id=%s',(d['patient_id'],)).fetchone()
        m=cur.execute('SELECT final_text,status FROM communications_cache WHERE msg_id=%s',(d['msg_id'],)).fetchone()
        if 'sms' not in candidates(c) or m['status']!='APPROVED':raise HTTPException(409,'MANUAL_BLOCKED')
        s=cur.execute('SELECT * FROM clinic_settings').fetchone()
        if quiet_until(datetime.now(timezone.utc),c['quiet_hours_tz'],s['quiet_start_hour'],s['quiet_end_hour']) or (not d['override_reason'] and limited(cur,d['patient_id'],s['freq_cap_days'],False)):raise HTTPException(422,'CONTACT_WINDOW')
        return {'text':append_clinic_cta(m['final_text'],s,d)['sms'],'phone':c['phone']}



@router.post('/deliveries/{delivery_id}/confirm')
def confirm_manual(delivery_id:uuid.UUID):
    with connect() as db,db.cursor(row_factory=dict_row) as cur:
        d=cur.execute("SELECT * FROM communication_deliveries WHERE delivery_id=%s FOR UPDATE",(delivery_id,)).fetchone()
        if not d or d['status']!='MANUAL' or d['is_dry_run']:raise HTTPException(409,'NO_MANUAL_TASK')
        cur.execute('SELECT pg_advisory_xact_lock(%s)',(d['patient_id'],))
        c=cur.execute('SELECT * FROM patient_contacts_private WHERE patient_id=%s FOR SHARE',(d['patient_id'],)).fetchone()
        s=cur.execute('SELECT * FROM clinic_settings').fetchone()
        if 'sms' not in candidates(c) or sandbox():raise HTTPException(422,'CONTACT_BLOCKED')
        if limited(cur,d['patient_id'],s['freq_cap_days'],False) and not d['override_reason']:raise HTTPException(422,'FREQUENCY_CAP')
        m=cur.execute("UPDATE communications_cache SET status='SENT' WHERE msg_id=%s AND status='APPROVED' RETURNING msg_id",(d['msg_id'],)).fetchone()
        if not m:raise HTTPException(409,'NOT_APPROVED')
        cur.execute("UPDATE communication_deliveries SET status='SENT',sent_at=now() WHERE delivery_id=%s",(delivery_id,))
    return {'ok':True}
