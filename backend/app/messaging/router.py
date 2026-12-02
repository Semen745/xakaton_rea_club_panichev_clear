import hashlib
import os
from datetime import datetime,timedelta,time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

CHANNELS=('telegram','email','sms')


def email_fingerprint(email):
    return hashlib.sha256(email.strip().casefold().encode()).hexdigest() if email else None


def test_recipients():
    return {
        address.strip().casefold()
        for address in os.getenv("MESSAGING_TEST_EMAILS", "").split(",")
        if address.strip()
    }


def is_test_email_target(contact, is_demo):
    return bool(
        is_demo and contact and (contact.get("email") or "").casefold() in test_recipients()
    )


def telegram_test_build():
    if os.getenv('MESSAGING_TELEGRAM_TEST_BUILD', '').lower() != 'true':
        return False
    if os.getenv('MESSAGING_DRY_RUN', 'true').lower() == 'false':
        return False
    try:
        url = urlsplit(os.getenv('APP_PUBLIC_URL', 'http://localhost:3000'))
        return url.scheme in ('http', 'https') and url.hostname in ('localhost', '127.0.0.1', '::1')
    except ValueError:
        return False


def is_test_telegram_patient(patient_id, identity_source):
    return telegram_test_build() or (
        identity_source == 'telegram-link-test'
        and str(patient_id) in {
            entry.strip() for entry in os.getenv('MESSAGING_TEST_TELEGRAM_PATIENT_ID', '').split(',')
        }
    )


def telegram_neutral_mode():
    return os.getenv('TG_PRIVACY_MODE', '').strip().lower() == 'neutral'


def telegram_live_enabled():
    return os.getenv('MESSAGING_TELEGRAM_LIVE', '').lower() == 'true'


def public_clinic_url(value):
    try:
        url = urlsplit(value or '')
        host = url.hostname or ''
        return (
            url.scheme == 'https' and '.' in host and not url.username
            and host not in ('example.com', 'example.org', 'example.net')
            and not host.endswith(('.example', '.invalid', '.test', '.localhost', '.local'))
        )
    except ValueError:
        return False


def telegram_subscribed(c):
    return bool(c and c['id_telegram'] and c['tg_bot_started'] and c.get('telegram_consent_given')
                and c.get('telegram_status') == 'ACTIVE' and 'telegram' not in c['opt_out_channels'])


def telegram_notifications_only(c, clinic):
    return telegram_subscribed(c) and not (
        c['consent_pdn'] and c['consent_marketing'] and public_clinic_url(clinic['privacy_policy_url'])
    )


def candidates(c,preferred='auto', *, test_telegram=False):
    if not c:
        return []
    telegram = telegram_subscribed(c)
    if test_telegram:
        return ['telegram'] if telegram else []
    if not c['consent_pdn'] or not c['consent_marketing']:
        return []
    valid={'telegram':telegram,
           'email':c['email'] and c['email_status']=='VALID','sms':c['phone']}
    order=[preferred if preferred!='auto' else c['preferred_channel'],*CHANNELS]
    return [k for k in dict.fromkeys(order) if valid.get(k) and k not in c['opt_out_channels']]

def quiet_until(now,tz,start,end):
    local=now.astimezone(ZoneInfo(tz))
    h=local.hour
    quiet=(start<=h<end) if start<end else (h>=start or h<end) if start>end else False
    if quiet:
        day=local.date()+timedelta(days=int(start>end and h>=start))
        return datetime.combine(day,time(end,5),local.tzinfo)
