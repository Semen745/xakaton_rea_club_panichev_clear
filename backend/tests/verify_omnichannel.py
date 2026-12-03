"""Run only on a disposable database named ilfa_test_*. No provider calls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os,uuid,hmac,hashlib,json
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.app.db import connect, TELEGRAM_MIGRATION
from backend.app.etl.etl import run
from backend.app.routers.omnichannel import router,public
from backend.app.routers.telegram_links import router as telegram_router
from backend.app.messaging.dispatcher import process_one
from backend.app.messaging.router import quiet_until

def verify():
    assert os.environ['PGDATABASE'].startswith('ilfa_test_')
    os.environ['MESSAGING_ADMIN_TOKEN']=uuid.uuid4().hex
    os.environ['MESSAGING_DRY_RUN']='true'
    app=FastAPI()
    app.include_router(router)
    app.include_router(public)
    app.include_router(telegram_router)
    api=TestClient(app,headers={'Authorization':'Bearer '+os.environ['MESSAGING_ADMIN_TOKEN']})
    migration=(Path(__file__).parents[1]/'sql/migrations/002_contacts_and_omnichannel.sql').read_text(encoding='utf8')
    with connect() as db:
        before=db.execute('SELECT count(*) FROM visits').fetchone()[0]
        db.execute(migration);db.execute(migration)
        telegram_migration = TELEGRAM_MIGRATION.read_text(encoding='utf-8')
        db.execute(telegram_migration)
        db.execute(telegram_migration)
        assert db.execute('SELECT count(*) FROM visits').fetchone()[0]==before
        for t in ('communication_deliveries', 'patient_contacts_private', 'visit_raw_private'):
            assert not db.execute("SELECT has_table_privilege('ilfa_analytics_reader',%s,'SELECT')",(t,)).fetchone()[0]
    patient_name = 'Тест ' + uuid.uuid4().hex
    with TemporaryDirectory() as directory:
        card = Path(directory) / f'{uuid.uuid4().hex}.html'
        card.write_text(
            f'<table><tr><td>ФИО</td><td>{patient_name}</td></tr>'
            '<tr><td>ID пациента</td><td>qa-omnichannel</td></tr>'
            '<tr><td>Дата визита</td><td>02.01.2030</td></tr>'
            '<tr><td>Наименование</td><td>Количество</td><td>Цена</td><td>Сумма</td></tr>'
            '<tr><td>Осмотр</td><td>1</td><td>500</td><td>500</td></tr></table>',
            encoding='utf-8',
        )
        assert run(card)['new_visits'] == 1
    fullwidth_name = patient_name[:5] + ''.join(chr(ord(c) + 0xFEE0) for c in patient_name[5:])
    imported = api.post(
        '/api/patients/contacts/import',
        files={'file': ('contacts.csv', f'full_name,email\n{fullwidth_name},test@example.invalid\n'.encode('utf-8'), 'text/csv')},
    )
    assert imported.status_code == 200 and imported.json() == dict(matched=1, updated=1, skipped=0, errors=0)
    with connect() as db:
        pid = db.execute(
            'SELECT patient_id FROM patients WHERE full_name_norm=%s', (patient_name.casefold(),)
        ).fetchone()[0]
        assert db.execute(
            'SELECT email FROM patient_contacts_private WHERE patient_id=%s', (pid,)
        ).fetchone()[0] == 'test@example.invalid'
        mid=db.execute("INSERT INTO communications_cache(patient_id,trigger_code,tone_style,generated_text_masked,final_text,status) VALUES(%s,'TEST','neutral','TEST','TEST','DRAFT') RETURNING msg_id",(pid,)).fetchone()[0]
    url=f'/api/messages/{mid}/send'
    req={'idempotency_key':str(uuid.uuid4())}
    assert api.post(url,json=req).status_code==409
    with connect() as db:db.execute("UPDATE communications_cache SET status='APPROVED' WHERE msg_id=%s",(mid,))
    assert api.post(url,json=req).status_code==422
    assert api.put('/api/settings/clinic',json=dict(clinic_name='Тест',booking_url='https://example.invalid/book?v=1',telegram_channel_url='https://t.me/example',quiet_end_hour=0,quiet_start_hour=0)).status_code==200
    contact=f'/api/patients/{pid}/contacts'
    assert api.patch(contact,json=dict(email='test@example.invalid',id_telegram=123,tg_bot_started=True,max_contact='456',email_status='VALID',consent_marketing=True,consent_pdn=True)).status_code==200
    status_path=f'/api/patients/{pid}/telegram'
    for disabled_channel in ('sms','email'):
        assert api.post(url,json={**req,'channel':disabled_channel}).status_code==422
    assert api.patch(contact,json={'opt_out_channels':['email','telegram']}).status_code==200
    assert api.patch(contact,json={'opt_out_channels':[]}).status_code==200
    visible_contact=api.get(contact).json()
    assert visible_contact['opt_out_channels']==[]
    assert 'email' not in visible_contact and 'test_email_available' not in visible_contact
    with connect() as db:
        assert db.execute('SELECT opt_out_channels FROM patient_contacts_private WHERE patient_id=%s',(pid,)).fetchone()[0]==['email']
        db.execute("""INSERT INTO communication_deliveries(msg_id,patient_id,channel,is_dry_run,idempotency_key)
            VALUES(%s,%s,'email',true,%s),(%s,%s,'sms',true,%s)""",(mid,pid,uuid.uuid4(),mid,pid,uuid.uuid4()))
    assert api.get(status_path,headers={'Authorization':'wrong'}).status_code==403
    assert api.get(status_path).json()=={'status':'NOT_LINKED'}
    assert api.post(f'{status_path}/link-token').status_code==404
    assert api.post(url,json={**req,'channel':'telegram'}).json()['detail']=='NO_CHANNEL'
    with connect() as db:
        db.execute("""UPDATE patient_contacts_private SET tg_bot_started=true,
            telegram_consent_given=true, telegram_status='ACTIVE' WHERE patient_id=%s""",(pid,))
    with ThreadPoolExecutor(2) as pool:
        sends=list(pool.map(lambda _:api.post(url,json=req).json(),range(2)))
    assert sends[0]['delivery_id']==sends[1]['delivery_id']
    with patch('backend.app.messaging.dispatcher.deliver',return_value=('PERMANENT',None)) as provider:
        assert process_one()
        assert not process_one()
        provider.assert_called_once()
        assert provider.call_args.args[0]=='telegram'
    with connect() as db:
        rows=db.execute('SELECT channel,status,tracking_uuid FROM communication_deliveries WHERE msg_id=%s ORDER BY created_at',(mid,)).fetchall()
        assert {r[:2] for r in rows}=={('telegram','BLOCKED'),('email','QUEUED'),('sms','QUEUED')}
        assert db.execute('SELECT action FROM telegram_consent_log WHERE patient_id=%s',(pid,)).fetchone()[0]=='REVOKED_PROVIDER_BLOCKED'
        db.execute("""UPDATE patient_contacts_private SET tg_bot_started=true,
            telegram_status='ACTIVE',telegram_consent_given=true WHERE patient_id=%s""",(pid,))
        second=db.execute("INSERT INTO communications_cache(patient_id,trigger_code,tone_style,generated_text_masked,final_text,status) VALUES(%s,'TEST2','neutral','TEST','TEST','APPROVED') RETURNING msg_id",(pid,)).fetchone()[0]
    assert api.post(f'/api/messages/{second}/send',json={'idempotency_key':str(uuid.uuid4())}).status_code==200
    with patch('backend.app.messaging.dispatcher.deliver',return_value=('SIMULATED',None)):
        assert process_one()
    assert api.post(url,json={'idempotency_key':str(uuid.uuid4())}).json()['detail']=='FREQUENCY_CAP'
    telegram_tracking=next(r[2] for r in rows if r[0]=='telegram')
    click=api.get('/r/'+str(telegram_tracking),follow_redirects=False)
    assert click.status_code==302 and 'utm_campaign=care' in click.headers['location']
    history=api.get(f'/api/messages/{mid}/deliveries').json()
    assert len(history)==1 and history[0]['channel']=='telegram' and history[0]['clicked_at']
    assert quiet_until(datetime(2030,1,1,20,tzinfo=timezone.utc),'Europe/Moscow',20,9).hour==9
    assert api.post('/api/webhooks/email',json={}).status_code==422
    assert api.get(contact,headers={'Authorization':'wrong'}).status_code==403
    print('PASS migration twice; visits',before,'; role isolation; approval; consent; concurrent send; retired channels isolated; Telegram failure and cap; quiet hours; tracking; authorization')
if __name__=='__main__':verify()
