from urllib.error import HTTPError,URLError
import smtplib
from ..base import BaseChannelAdapter
from . import telegram_adapter,max_adapter,email_adapter,sms_adapter

ADAPTERS:dict[str,BaseChannelAdapter]={'telegram':telegram_adapter.send,'max':max_adapter.send,
    'email':email_adapter.send,'sms':sms_adapter.send}

def deliver(channel,c,msg,d):
    if d['is_dry_run']:return 'SIMULATED',None
    try:
        return ADAPTERS[channel](c,msg,d)
    except HTTPError as exc:
        return ('PERMANENT' if exc.code in (403,404) else 'RETRY' if exc.code==429 or exc.code>=500 else 'FAILED'),None
    except smtplib.SMTPRecipientsRefused as exc:
        return ('PERMANENT' if all(v[0]>=500 for v in exc.recipients.values()) else 'RETRY'),None
    except smtplib.SMTPResponseException as exc:
        return ('RETRY' if exc.smtp_code<500 else 'FAILED'),None
    except URLError as exc:
        return ('RETRY' if isinstance(exc.reason,ConnectionRefusedError) else 'UNCERTAIN'),None
    except (OSError,ValueError,KeyError,smtplib.SMTPException):
        return 'UNCERTAIN',None
