import os,time
from datetime import datetime,timezone
from psycopg.rows import dict_row
from ..db import connect
from .router import telegram_neutral_mode,candidates,email_fingerprint,is_test_email_target,is_test_telegram_patient,public_clinic_url,quiet_until,telegram_live_enabled,telegram_notifications_only,test_recipients
from .renderer import append_clinic_cta
from .adapters import deliver

def sandbox():
    return os.getenv('MESSAGING_DRY_RUN','true').lower()!='false'

def limited(cur,pid,days,dry):
    return cur.execute("""SELECT 1 FROM communication_deliveries WHERE patient_id=%s AND is_dry_run=%s
        AND sent_at>now()-%s*interval '1 day' LIMIT 1""",(pid,dry,days)).fetchone()

def process_one():
    # Commit the claim before contacting a provider. An interrupted claim requires reconciliation.
    with connect() as db,db.cursor(row_factory=dict_row) as cur:
        d=cur.execute("""SELECT * FROM communication_deliveries WHERE channel='telegram' AND status='QUEUED' AND next_retry_at<=now()
            ORDER BY next_retry_at LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()
        if not d:return False
        cur.execute("UPDATE communication_deliveries SET status='PROCESSING' WHERE delivery_id=%s",(d['delivery_id'],))
    with connect() as db,db.cursor(row_factory=dict_row) as cur:
        pid=d['patient_id']
        cur.execute('SELECT pg_advisory_xact_lock(%s)',(pid,))
        m=cur.execute("""SELECT m.status, m.final_text, p.is_demo, p.identity_source FROM communications_cache m
            JOIN patients p USING (patient_id) WHERE m.msg_id=%s FOR UPDATE OF m""",(d['msg_id'],)).fetchone()
        c=cur.execute('SELECT * FROM patient_contacts_private WHERE patient_id=%s FOR SHARE',(pid,)).fetchone()
        s=cur.execute('SELECT * FROM clinic_settings').fetchone()
        test_telegram = d['channel'] == 'telegram' and is_test_telegram_patient(pid, m['identity_source'])
        choices=candidates(c,test_telegram=test_telegram)
        live_telegram = (d['channel'] == 'telegram' and not d['is_dry_run']
                         and not m['is_demo'] and telegram_live_enabled())
        notification_only = live_telegram and not test_telegram and telegram_notifications_only(c, s)
        if live_telegram:
            choices = ['telegram'] if notification_only or 'telegram' in choices else []
        test_live = d['channel']=='email' and not d['is_dry_run'] and bool(test_recipients()) and not (test_telegram or live_telegram)
        test_delivery = test_live or test_telegram
        if test_live:
            choices = ['email'] if 'email' in choices and is_test_email_target(c, m['is_demo']) else []
        status='FAILED'
        reason=None
        provider=None
        later=None
        if m['status']!='APPROVED' or d['channel'] not in choices:reason='APPROVAL_OR_CONSENT_CHANGED'
        elif d['recipient_email_hash'] and d['recipient_email_hash'] != email_fingerprint(c['email']):reason='EMAIL_CHANGED'
        elif live_telegram and not test_telegram and not (c['phone'] and c['phone_verified_on']):
            reason='TELEGRAM_PHONE_REQUIRED'
        elif not (test_delivery or notification_only) and not s['booking_url']:reason='CTA_MISSING'
        elif cur.execute("SELECT 1 FROM communication_deliveries WHERE patient_id=%s AND is_dry_run=%s AND channel='telegram' AND delivery_id<>%s AND status IN ('UNCERTAIN','PROCESSING') AND created_at<%s LIMIT 1",(pid,d['is_dry_run'],d['delivery_id'],d['created_at'])).fetchone():
            reason='PREVIOUS_ATTEMPT_UNRESOLVED'
        elif not d['is_dry_run'] and sandbox() and not (test_delivery or live_telegram):reason='LIVE_DISABLED'
        elif not test_telegram and not d['override_reason'] and limited(cur,pid,s['freq_cap_days'],d['is_dry_run']):reason='FREQUENCY_CAP'
        elif not test_delivery and (later:=quiet_until(datetime.now(timezone.utc),c['quiet_hours_tz'],s['quiet_start_hour'],s['quiet_end_hour'])):
            status='QUEUED'
        else:
            if d['channel']=='telegram' and telegram_neutral_mode():
                text = 'Клиника «Ильфа» напоминает о плановом осмотре.'
                payload = {'body': text, 'plain': text, 'buttons': [
                    ('Записаться на приём', 'https://ilfa-dent.ru/lechenie#booking'),
                ]}
            elif notification_only:
                text = 'У вас новое уведомление от клиники. За подробностями обратитесь в регистратуру.'
                payload = {'body': text, 'plain': text, 'buttons': []}
            else:
                payload=append_clinic_cta(
                    m['final_text'], s, d, include_links=not test_delivery
                    and (not live_telegram or public_clinic_url(os.getenv('APP_PUBLIC_URL'))),
                )
            booking = payload['buttons'][0][1] if payload['buttons'] else None
            cur.execute('UPDATE communication_deliveries SET rendered_text=%s,booking_link_final=%s WHERE delivery_id=%s',
                        (payload['sms'] if d['channel']=='sms' else payload['plain'],booking,d['delivery_id']))
            status,provider=deliver(d['channel'],c,payload,dict(d, is_demo=m['is_demo']))
            if status in ('SMTP_AUTH_FAILED', 'SMTP_FOREIGN_HOST_BLOCKED'):
                status, reason = 'FAILED', status
            if status == 'SMTP_DATA_REJECTED':
                status, reason = 'FAILED', 'SMTP_DATA_REJECTED'
            if status=='SANDBOX_NO_TOKEN':
                status='SIMULATED'
                cur.execute('UPDATE communication_deliveries SET is_dry_run=true WHERE delivery_id=%s',(d['delivery_id'],))
            if status=='RETRY' and d['attempts']<3:
                cur.execute("UPDATE communication_deliveries SET status='QUEUED',attempts=attempts+1,next_retry_at=now()+%s*interval '1 minute' WHERE delivery_id=%s",([1,10,60][d['attempts']],d['delivery_id']))
                return True
            if status=='PERMANENT' and d['recipient_email_hash']:
                status, reason = 'FAILED', 'EMAIL_RECIPIENT_REJECTED'
            if status=='PERMANENT':
                if d['channel']=='telegram':
                    cur.execute("""WITH blocked AS (
                        UPDATE patient_contacts_private SET tg_bot_started=false,
                        telegram_status='BLOCKED',telegram_consent_given=false,telegram_consent_at=NULL
                        WHERE patient_id=%s RETURNING patient_id,id_telegram)
                        INSERT INTO telegram_consent_log(patient_id,telegram_chat_id,action,consent_version)
                        SELECT patient_id,id_telegram,'REVOKED_PROVIDER_BLOCKED',%s FROM blocked""",
                        (pid,os.getenv('TG_CONSENT_VERSION','v1.0-2026-12')))
                    status,reason='BLOCKED','TG_FORBIDDEN'
                else:
                    column={'max':"max_status='BLOCKED'",'email':"email_status='BOUNCED'"}[d['channel']]
                    cur.execute('UPDATE patient_contacts_private SET '+column+' WHERE patient_id=%s',(pid,))
                used={r['channel'] for r in cur.execute('SELECT channel FROM communication_deliveries WHERE msg_id=%s AND idempotency_key=%s AND is_dry_run=%s',(d['msg_id'],d['idempotency_key'],d['is_dry_run']))}
                next_ch=next((k for k in choices if k not in used),None)
                if next_ch:
                    cur.execute('INSERT INTO communication_deliveries(msg_id,patient_id,channel,is_dry_run,idempotency_key,override_reason) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',(d['msg_id'],pid,next_ch,d['is_dry_run'],d['idempotency_key'],d['override_reason']))
            if status=='SENT':
                cur.execute("UPDATE communications_cache SET status='SENT' WHERE msg_id=%s",(d['msg_id'],))
        cur.execute("""UPDATE communication_deliveries SET status=%s,error_code=%s,provider_id=%s,
            next_retry_at=coalesce(%s,next_retry_at),sent_at=CASE WHEN %s IN ('SENT','SIMULATED') THEN now() END
            WHERE delivery_id=%s""",(status,reason,provider,later,status,d['delivery_id']))
    return True

if __name__=='__main__':
    while True:
        try:
            if not process_one():time.sleep(1)
            else:time.sleep(.05)
        except Exception:
            time.sleep(5)
