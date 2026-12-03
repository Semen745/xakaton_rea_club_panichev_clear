"""ILFA patient cabinet and Telegram reminders in clinic and demo modes."""

import json
import logging
import os
from datetime import timezone
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo
import re
import secrets
import sqlite3
import time
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import psycopg


CONNECT_DEMO = "🔔 Подключить Демо 1"
OTHER_PROFILE = "👤 Другой профиль"
TEST_NOTICE = "📩 Проверить уведомления"
STATUS = "📋 Мои уведомления"
STOP = "🔕 Отключить"
SHOW_HELP = "❔ Помощь"
ADMIN_PANEL = "📊 Обзор бота"
FAMILY = "👨‍👩‍👧 Моя семья"
CHILDREN = {"Соколова Анна": "Демо пациент 1", "Соколов Илья": "Демо пациент 2"}
CLINIC = "🏥 Клиника и запись"
HOME = "Главное меню"
BOOK = "Записаться на приём"
CONTACTS = "Связаться с клиникой"
PROFILE = "Мой профиль"
REMINDERS = "Мои напоминания"
VISITS = "История визитов"
NEXT_STEP = "Рекомендованный шаг"
CONNECT = "Подключить профиль"
SHARE_CONTACT = "Поделиться телефоном"
TURN_OFF = "Отключить напоминания"
CONFIRM_STOP = "Подтвердить отключение"
DEMO_PROFILES = "Выбрать демопрофиль"
BOOK_LABELS = (BOOK, "Записаться", "📅 Запись на приём")
CONTACT_LABELS = (CONTACTS, "Контакты", "📍 Адрес и телефон")
VISIT_LABELS = (VISITS, "🗓 Последние визиты")
HOME_LABELS = (HOME, "🏠 Главное меню")
MOSCOW = ZoneInfo("Europe/Moscow")
CLINIC_WEBSITE = "https://ilfa-dent.ru/"
VISIT_REASONS = {
    "WARRANTY_OR_CONTROL": "Контроль, гарантия или осмотр",
    "FREE_CONSULT": "Бесплатная консультация",
    "PAYMENT_OR_DOCS": "Оплата или документы",
    "CANCELLED_OR_RESCHEDULED": "Запись отменена или перенесена",
    "NO_SHOW": "Визит не состоялся",
}
TRIGGER_ACTIONS = {
    "IMPLANT_NO_CROWN": "Согласовать контроль после установки импланта",
    "ORTHO_CONTROL": "Согласовать контрольный приём у ортодонта",
    "ENDO_FOLLOWUP": "Согласовать осмотр после лечения каналов",
    "DIAG_NO_TREATMENT": "Обсудить с врачом план лечения",
    "HYGIENE_OVERDUE": "Согласовать визит на профессиональную гигиену",
    "PERIO_SUPPORT": "Согласовать контрольный пародонтологический осмотр",
    "KIDS_CHECKUP": "Согласовать профилактический детский осмотр",
}


def keyboard(*rows):
    return {"keyboard": [[button if isinstance(button, dict) else {"text": button} for button in row]
                         for row in rows], "resize_keyboard": True, "is_persistent": True}


MENU = keyboard((BOOK,), (REMINDERS, PROFILE), (CONTACTS,))
COMMANDS = [
    {"command": "start", "description": "Открыть меню"},
    {"command": "link", "description": "Подключить демопрофиль"},
    {"command": "test", "description": "Проверить уведомления"},
    {"command": "status", "description": "Проверить подключение профиля"},
    {"command": "stop", "description": "Отключить уведомления"},
    {"command": "help", "description": "Как пользоваться ботом"},
]
ADMIN_MENU = {**MENU, "keyboard": [[{"text": ADMIN_PANEL}], *MENU["keyboard"]]}


def choices(*labels):
    return keyboard(*((label,) for label in (*labels, HOME)))


def public_link(value):
    try:
        parsed = urlsplit(value or "")
        host = parsed.hostname or ""
        if (parsed.scheme == "https" and "." in host and not parsed.username and not parsed.password
                and host not in ("example.com", "example.org", "example.net")
                and not host.endswith((".invalid", ".example", ".test", ".localhost", ".local"))):
            return value
    except ValueError:
        pass
    return ""

def card(title, *sections):
    return "\n\n".join((f"<b>{escape(title, quote=False)}</b>",
                         *(escape(part.strip(), quote=False) for part in sections if part and part.strip())))


def booking_reply(name, url, phone):
    link = public_link(url)
    if link:
        contact = f"Регистратура: {phone}" if phone else ""
        text = card("Запись на приём", f"{name}. Выберите удобное время на сайте клиники.", contact)
        return text, {"inline_keyboard": [[{"text": "Открыть онлайн-запись", "url": link}]]}
    detail = f"Позвоните в регистратуру: {phone}" if phone else "Клиника пока не указала способ записи."
    return card("Запись на приём", name, detail), MENU


def contacts_text(name, address, phone, support=None):
    rows = (("Адрес", address), ("Регистратура", phone), ("Сайт", CLINIC_WEBSITE), ("Поддержка", support))
    contacts = "\n".join(f"{label}: {value}" for label, value in rows if value)
    return card(name, contacts)


def patient_profile(db, patient_id, chat_id, *, policy_ready, test_build, test_patient_ids):
    row = db.execute("""
        SELECT p.full_name_norm, p.birth_date, c.phone,
               (SELECT max(v.visit_date) FROM ilfa.visits v
                WHERE v.patient_id = p.patient_id AND v.visit_date <= CURRENT_DATE
                  AND COALESCE(v.empty_reason_code, '') NOT IN
                      ('CANCELLED_OR_RESCHEDULED', 'NO_SHOW', 'PAYMENT_OR_DOCS'))
        FROM ilfa.patients p
        JOIN ilfa.patient_contacts_private c USING (patient_id)
        WHERE p.patient_id = %s AND c.id_telegram = %s
          AND c.tg_bot_started AND c.telegram_consent_given AND c.telegram_status = 'ACTIVE'
          AND NOT 'telegram' = ANY(c.opt_out_channels)
          AND ((NOT p.is_demo AND %s AND c.consent_pdn AND c.consent_marketing
                AND c.phone_verified_on IS NOT NULL AND c.phone IS NOT NULL)
               OR (%s AND p.is_demo)
               OR (p.identity_source = 'telegram-link-test' AND p.patient_id::text = ANY(%s)))
    """, (patient_id, chat_id, policy_ready, test_build, test_patient_ids)).fetchone()
    if row is None:
        return None

    name, birthday, phone, last_visit = row
    patient_name = name.strip().title() or "Не указано"
    birth_label = f"{birthday:%d.%m.%Y}" if birthday else "Не указана"
    phone_label = f"+7 ••• ••• {phone[-4:-2]} {phone[-2:]}" if phone else "Не указан"
    last_visit_label = f"{last_visit:%d.%m.%Y}" if last_visit else "Пока нет записей"
    return card(
        "Мой профиль",
        f"ФИО: {patient_name}\nНомер карточки: {patient_id}\nДата рождения: {birth_label}\nТелефон: {phone_label}",
        f"Последний визит: {last_visit_label}\nНапоминания: включены",
        "Если данные изменились, свяжитесь с клиникой.",
    )


def recent_visits(db, patient_ids, *, demo_only=False):
    return db.execute("""
        SELECT v.patient_id, v.visit_date, v.empty_reason_code, items.services
        FROM ilfa.visits v
        LEFT JOIN LATERAL (
            SELECT ARRAY(
                SELECT DISTINCT left(trim(s.raw_service_name), 120)
                FROM ilfa.services_rendered s
                WHERE s.visit_id = v.visit_id AND s.patient_id = v.patient_id AND trim(s.raw_service_name) <> ''
                ORDER BY 1 LIMIT 3
            ) AS services
        ) items ON true
        WHERE v.patient_id = ANY(%s) AND v.visit_date <= CURRENT_DATE
          AND (NOT %s OR EXISTS (
              SELECT 1 FROM ilfa.demo_patients d WHERE d.patient_id = v.patient_id
          ))
        ORDER BY v.visit_date DESC, v.visit_id DESC LIMIT 5
    """, (patient_ids, demo_only)).fetchall()


def visit_history(rows, profiles=None):
    records = []
    for patient_id, day, reason, services in rows:
        title = f"{day:%d.%m.%Y}"
        if profiles:
            title += f" · {profiles[patient_id]}"
        detail = "Услуги: " + "; ".join(services) if services else VISIT_REASONS.get(
            reason, "В карточке нет сведений об услугах или причине визита."
        )
        records.append(f"{title}\n{detail}")
    return card("История визитов", *(records or ["Записей о визитах пока нет."]))


def recommended_step(db, patient_id):
    row = db.execute("""
        SELECT trigger_code, NULLIF(trim(next_best_service), ''), NULLIF(trim(trigger_reason), '')
        FROM ilfa.patient_analytics_mart WHERE patient_id=%s
    """, (patient_id,)).fetchone()
    if not row:
        return None, None
    trigger, step, reason = row
    return step or TRIGGER_ACTIONS.get(trigger), reason


def cabinet_date(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(MOSCOW).strftime("%d.%m.%Y")


HELP = ("Для записи и контактов подключение не требуется. В «Моём профиле» можно выбрать "
        "вымышленный профиль и проверить уведомления. Отправьте /start, чтобы вернуться в главное меню.")
PROFILE_HELP = "Введите номер в форме «Демо 2». Доступны только вымышленные профили."
NOTICE = "Ильфа: в демо-кабинете появилось новое одобренное напоминание."
DEMO_NAME = re.compile(r"демо(?: пациент)? ([1-9][0-9]{0,11})", re.IGNORECASE)


class TelegramError(Exception):
    def __init__(self, code=0, retry_after=0):
        super().__init__(f"Telegram API code {code}")
        self.code = code
        self.retry_after = retry_after


class Telegram:
    def __init__(self, token):
        self.url = f"https://api.telegram.org/bot{token}/"

    def call(self, method, **params):
        request = Request(
            self.url + method,
            data=json.dumps(params).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=15) as response:
                result = json.load(response)
        except HTTPError as error:
            with error:
                try:
                    retry_after = json.load(error).get("parameters", {}).get("retry_after", 0)
                except (ValueError, OSError):
                    retry_after = 0
            raise TelegramError(error.code, retry_after) from None
        except (URLError, OSError, ValueError):
            raise TelegramError() from None
        if not result.get("ok"):
            raise TelegramError(
                result.get("error_code", 0), result.get("parameters", {}).get("retry_after", 0)
            )
        return result["result"]

    def send(self, chat_id, text, menu=MENU, *, private=False):
        params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                  "link_preview_options": {"is_disabled": True}}
        if private:
            params["protect_content"] = True
        if menu is not None:
            params["reply_markup"] = menu
        self.call("sendMessage", **params)


class ClinicBot:
    AGREE_BUTTON = "Подключить напоминания"
    DECLINE_BUTTON = "Отказаться"

    def __init__(self, telegram, dsn):
        self.telegram = telegram
        self.dsn = dsn
        self.consent_version = os.getenv("TG_CONSENT_VERSION", "v1.0-2026-12")
        self.test_patient_ids = [
            entry.strip() for entry in os.getenv("MESSAGING_TEST_TELEGRAM_PATIENT_ID", "").split(",")
            if entry.strip().isascii() and entry.strip().isdecimal()
        ]

    @staticmethod
    def test_build_enabled():
        if os.getenv("MESSAGING_TELEGRAM_TEST_BUILD", "").lower() != "true":
            return False
        if os.getenv("MESSAGING_DRY_RUN", "true").lower() == "false":
            return False
        try:
            url = urlsplit(os.getenv("APP_PUBLIC_URL", "http://localhost:3000"))
            return url.scheme in ("http", "https") and url.hostname in ("localhost", "127.0.0.1", "::1")
        except ValueError:
            return False

    def connection(self):
        return psycopg.connect(self.dsn, connect_timeout=5)

    def handle(self, update):
        message = update.get("message", {})
        chat = message.get("chat", {})
        if chat.get("type") != "private":
            return
        chat_id = chat["id"]
        test_build = self.test_build_enabled()
        neutral = os.getenv('TG_PRIVACY_MODE', '').strip().lower() == 'neutral'
        input_text = (message.get("text") or "").strip()
        parts = input_text.split(maxsplit=1)
        command = parts[0].split("@", 1)[0].lower() if parts else ""
        menu = MENU
        private = False
        link_menu = keyboard(({"text": SHARE_CONTACT, "request_contact": True},), (CONTACTS, HOME))
        with self.connection() as db:
            name, address, phone, booking, support, privacy = db.execute(
                """SELECT clinic_name,clinic_address,clinic_phone,booking_url,support_contact,privacy_policy_url
                   FROM ilfa.clinic_settings WHERE singleton""").fetchone()
            ready = self.policy_ready(privacy)
            subscription = db.execute("""SELECT c.patient_id,
                    (%s OR (c.consent_pdn AND c.consent_marketing AND %s)
                      OR (p.identity_source='telegram-link-test' AND p.patient_id::text=ANY(%s))) AS can_view,
                    ((c.consent_pdn AND c.consent_marketing AND %s)
                      OR (%s AND p.is_demo)
                      OR (p.identity_source='telegram-link-test' AND p.patient_id::text=ANY(%s))) AS can_read_letter
                FROM ilfa.patient_contacts_private c
                JOIN ilfa.patients p USING(patient_id)
                WHERE c.id_telegram=%s AND (NOT p.is_demo OR %s)
                AND c.tg_bot_started AND c.telegram_status='ACTIVE' AND c.telegram_consent_given
                AND NOT 'telegram'=ANY(c.opt_out_channels)""",
                                 (test_build, ready, self.test_patient_ids,
                                  ready, test_build, self.test_patient_ids,
                                  chat_id, test_build)).fetchone()
            patient = subscription[:1] if subscription and subscription[1] and not neutral else None
            if command == "/stop" or input_text == CONFIRM_STOP:
                db.execute("SELECT pg_advisory_xact_lock(%s)", (chat_id,))
                db.execute("""UPDATE ilfa.tg_link_tokens SET expires_at=now()
                    WHERE chat_id=%s AND used_at IS NULL AND expires_at>now()""", (chat_id,))
                db.execute("""WITH changed AS (
                    UPDATE ilfa.patient_contacts_private SET tg_bot_started=false,
                    telegram_consent_given=false, telegram_status='UNSUBSCRIBED', telegram_consent_at=NULL,
                    opt_out_channels=CASE WHEN 'telegram'=ANY(opt_out_channels) THEN opt_out_channels
                                          ELSE array_append(opt_out_channels, 'telegram') END
                    WHERE id_telegram=%s AND telegram_status='ACTIVE' RETURNING patient_id)
                    INSERT INTO ilfa.telegram_consent_log(patient_id,telegram_chat_id,action,consent_version)
                    SELECT patient_id,%s,'REVOKED_BY_USER',%s FROM changed""", (chat_id, chat_id, self.consent_version))
                text = card("Напоминания отключены", "Подключить их снова можно в «Моём профиле».")
            elif input_text in (TURN_OFF, STOP) and subscription:
                text = card("Отключить напоминания?", "Клиника перестанет присылать их в этот чат. Подписку можно восстановить в профиле.")
                menu = choices(CONFIRM_STOP, PROFILE)
            elif input_text in (TURN_OFF, STOP):
                text = card("Напоминания уже отключены", "Управление подпиской доступно в «Моём профиле».")
            elif command in ("/agree", "/decline") or input_text in (self.AGREE_BUTTON, self.DECLINE_BUTTON):
                accepted = command == "/agree" or input_text == self.AGREE_BUTTON
                db.execute("SELECT pg_advisory_xact_lock(%s)", (chat_id,))
                pending = db.execute("""SELECT token_hash FROM ilfa.tg_link_tokens
                    WHERE chat_id=%s AND method='phone_share' AND used_at IS NULL AND expires_at>now()
                    ORDER BY expires_at DESC, token_hash LIMIT 1""", (chat_id,)).fetchone()
                if len(parts) > 1 and command in ("/agree", "/decline"):
                    text = card("Подтверждение подключения", "Выберите кнопку под сообщением или отправьте команду без кода.")
                elif pending:
                    text = self.finish(db, chat_id, pending[0], accepted)
                elif subscription and accepted:
                    text = card("Напоминания уже подключены", "Откройте «Мои напоминания», чтобы проверить подписку.")
                else:
                    text = card("Подключение профиля", "Поделитесь телефоном и подтвердите подключение.")
                    menu = link_menu
            elif message.get("contact") and not subscription:
                contact = message["contact"]
                digits = re.sub(r"\D", "", contact.get("phone_number", ""))
                if len(digits) == 11 and digits.startswith("8"):
                    digits = "7" + digits[1:]
                rows = []
                if contact.get("user_id") == chat_id and re.fullmatch(r"7[0-9]{10}", digits):
                    rows = db.execute("""SELECT p.patient_id, c.phone_verified_on, p.identity_source,
                            c.consent_pdn AND c.consent_marketing FROM ilfa.patients p
                        LEFT JOIN ilfa.patient_contacts_private c USING(patient_id)
                        WHERE (NOT p.is_demo OR %s)
                          AND (CASE WHEN %s THEN COALESCE(c.phone,p.phone_norm) ELSE c.phone END)=%s
                        LIMIT 2""", (test_build, test_build, "+" + digits)).fetchall()
                db.execute("SELECT pg_advisory_xact_lock(%s)", (chat_id,))
                self.expire_phone_requests(db, chat_id)
                if len(rows) != 1 or (not test_build and rows[0][1] is None):
                    text = card("Номер не удалось подтвердить", "Попросите клинику проверить номер в вашей карточке. После этого поделитесь номером ещё раз.")
                    menu = link_menu
                else:
                    patient_id, _, identity_source, clinic_consent = rows[0]
                    is_test = test_build or self.is_test_patient(patient_id, identity_source)
                    if test_build:
                        db.execute("""INSERT INTO ilfa.patient_contacts_private (patient_id, phone, phone_hash, source)
                            VALUES (%s,%s,%s,'telegram_test_build')
                            ON CONFLICT (patient_id) DO UPDATE SET phone=EXCLUDED.phone, phone_hash=EXCLUDED.phone_hash
                            WHERE patient_contacts_private.phone IS NULL""",
                                   (patient_id, "+" + digits, self.digest("+" + digits)))
                    token = secrets.token_urlsafe(24)
                    db.execute("""INSERT INTO ilfa.tg_link_tokens(token_hash,patient_id,expires_at,chat_id,method)
                        VALUES (%s,%s,now()+interval '10 minutes',%s,'phone_share')""",
                               (self.digest(token), patient_id, chat_id))
                    menu = {"keyboard": [[{"text": self.AGREE_BUTTON}, {"text": self.DECLINE_BUTTON}]],
                            "one_time_keyboard": True, "resize_keyboard": True}
                    text = self.phone_consent(privacy, is_test and not neutral, not neutral and clinic_consent and ready)
            elif command == "/id":
                text = card("Ваш Telegram ID", str(chat_id))
            elif input_text in BOOK_LABELS:
                text, menu = booking_reply(name, booking, phone)
            elif input_text in CONTACT_LABELS or input_text == CLINIC:
                text = contacts_text(name, address, phone, support)
                menu = choices(BOOK)
            elif input_text in (CONNECT, SHARE_CONTACT) and not subscription:
                text = card("Подключение профиля", "Нажмите «Поделиться телефоном». Мы сверим номер с карточкой клиники и попросим подтвердить подписку.")
                menu = link_menu
            elif input_text == PROFILE:
                if patient:
                    profile = patient_profile(db, patient[0], chat_id, policy_ready=ready,
                                              test_build=test_build, test_patient_ids=self.test_patient_ids)
                    text = profile or card("Мой профиль", "Профиль подключён. Напоминания включены.",
                                           "Чтобы открыть данные карточки в боте, уточните у клиники условия доступа.")
                    private = profile is not None
                    step, _ = recommended_step(db, patient[0])
                    actions = [VISITS, REMINDERS, CONTACTS, TURN_OFF]
                    if step:
                        actions.insert(1, NEXT_STEP)
                    menu = choices(*actions)
                elif subscription:
                    text = card("Мой профиль", "Общие уведомления включены.", "За сведениями о визитах обратитесь в клинику.")
                    menu = choices(REMINDERS, TURN_OFF)
                else:
                    text = card("Мой профиль", "Подключите профиль, чтобы получать напоминания клиники.")
                    menu = choices(CONNECT, CONTACTS)
            elif command == "/status" or input_text in (REMINDERS, STATUS):
                text, menu = self.reminders(db, subscription, neutral)
                private = bool(subscription and subscription[2] and not neutral)
            elif patient and input_text in VISIT_LABELS:
                private = True
                text = visit_history(recent_visits(db, [patient[0]]))
                menu = choices(BOOK, PROFILE)
            elif patient and input_text == NEXT_STEP:
                private = True
                step, reason = recommended_step(db, patient[0])
                if step:
                    text = card("Рекомендованный шаг", step, f"По истории визитов: {reason}" if reason else "")
                    menu = choices(BOOK, CONTACTS, PROFILE)
                else:
                    text = card("Рекомендованный шаг", "В карте пока нет рекомендации. Если нужен совет о следующем визите, свяжитесь с клиникой.")
                    menu = choices(CONTACTS, PROFILE)
            elif input_text in (*VISIT_LABELS, NEXT_STEP):
                text = card("Сведения о визитах", "За подробностями можно обратиться в клинику.")
                menu = choices(CONTACTS, PROFILE)
            else:
                status = ("Напоминания включены." if subscription else
                          "Чтобы получать напоминания, подключите профиль.")
                text = card(name, status, "Что хотите сделать?")
                if not subscription:
                    menu = keyboard(*MENU["keyboard"], (CONNECT,))
        self.telegram.send(chat_id, text, menu, private=private)

    @staticmethod
    def reminders(db, subscription, neutral):
        if not subscription:
            return (card("Мои напоминания", "Напоминания отключены. Подключите профиль, чтобы получать их в этом чате."),
                    choices(CONNECT, BOOK))
        menu = choices(BOOK, PROFILE)
        if neutral or not subscription[2]:
            return card("Мои напоминания", "Общие уведомления включены. Подробности можно уточнить в клинике."), choices(CONTACTS, PROFILE)
        row = db.execute("""SELECT updated_at, NULLIF(trim(final_text), '')
            FROM ilfa.communications_cache
            WHERE patient_id=%s AND status IN ('APPROVED','SENT')
            ORDER BY updated_at DESC, msg_id DESC LIMIT 1""", (subscription[0],)).fetchone()
        if not row:
            return card("Мои напоминания", "Напоминания включены. Одобренных напоминаний пока нет."), menu
        day, body = row
        detail = body or "Подробности можно уточнить в клинике."
        return card("Последнее напоминание", cabinet_date(day), detail), menu

    @staticmethod
    def expire_phone_requests(db, chat_id):
        db.execute("""UPDATE ilfa.tg_link_tokens SET expires_at=now()
            WHERE chat_id=%s AND method='phone_share' AND used_at IS NULL AND expires_at>now()""",
                   (chat_id,))

    @staticmethod
    def policy_ready(privacy):
        return bool(public_link(privacy))

    @staticmethod
    def phone_consent(privacy, is_test, can_view):
        footer = "Отключить уведомления можно командой /stop."
        if is_test:
            return card("Номер подтверждён", "Подключить тестовые напоминания в этом чате?", footer)
        if not can_view:
            return card("Номер подтверждён",
                        "Нажмите «Подключить напоминания», чтобы разрешить привязать этот чат и получать общие уведомления клиники.",
                        "В таких уведомлениях нет сведений о визитах или лечении.", footer)
        return card("Номер подтверждён",
                    "Нажмите «Подключить напоминания», чтобы разрешить клинике использовать ваш Telegram ID для писем и напоминаний в этом чате.",
                    footer, f"Политика обработки данных: {privacy}")

    @staticmethod
    def digest(token):
        import hashlib
        return hashlib.sha256(token.encode()).hexdigest()

    def is_test_patient(self, patient_id, identity_source):
        return (identity_source == "telegram-link-test"
                and str(patient_id) in self.test_patient_ids)

    def finish(self, db, chat_id, token_hash, accepted):
        db.execute("SELECT pg_advisory_xact_lock(%s)", (chat_id,))
        row = db.execute("""UPDATE ilfa.tg_link_tokens SET used_at=now()
            WHERE token_hash=%s AND chat_id=%s AND method='phone_share'
              AND used_at IS NULL AND expires_at>now()
            RETURNING patient_id,method""", (token_hash, chat_id)).fetchone()
        if not row:
            return card("Подтверждение истекло", "Поделитесь телефоном ещё раз и подтвердите подключение.")
        patient, method = row
        if method == "phone_share":
            self.expire_phone_requests(db, chat_id)
        if not accepted:
            return card("Подписка не оформлена", "Подключить напоминания можно позже в «Моём профиле».")
        existing = db.execute("SELECT patient_id FROM ilfa.patient_contacts_private WHERE id_telegram=%s", (chat_id,)).fetchone()
        if existing and existing[0] != patient:
            return card("Чат уже привязан", "Для изменения привязки обратитесь в клинику.")
        test_build = self.test_build_enabled()
        result = db.execute("""UPDATE ilfa.patient_contacts_private c SET id_telegram=%s,tg_bot_started=true,
            telegram_status='ACTIVE',telegram_consent_given=true,telegram_consent_at=now(),
            opt_out_channels=array_remove(c.opt_out_channels,'telegram')
            FROM ilfa.patients p WHERE c.patient_id=%s AND c.patient_id=p.patient_id AND (NOT p.is_demo OR %s)
            AND c.phone IS NOT NULL AND (c.phone_verified_on IS NOT NULL OR %s)
            AND NOT EXISTS (SELECT 1 FROM ilfa.patients other_patient
                LEFT JOIN ilfa.patient_contacts_private other USING (patient_id)
                WHERE (CASE WHEN %s THEN COALESCE(other.phone,other_patient.phone_norm) ELSE other.phone END)=c.phone
                  AND other_patient.patient_id<>c.patient_id AND (NOT other_patient.is_demo OR %s))
            AND (c.id_telegram IS NULL OR c.id_telegram=%s)
            RETURNING c.patient_id""", (chat_id, patient, test_build, test_build, test_build, test_build, chat_id)).fetchone()
        if not result:
            return card("Не удалось подключить профиль", "Поделитесь телефоном ещё раз. Если ошибка повторится, свяжитесь с клиникой.")
        db.execute("""INSERT INTO ilfa.telegram_consent_log(patient_id,telegram_chat_id,action,consent_version,link_method)
            VALUES (%s,%s,'GRANTED',%s,%s)""", (patient, chat_id, self.consent_version, method))
        return card("Напоминания подключены", "Проверить подписку можно в разделе «Мои напоминания».")


    def run(self):
        offset = 0
        while True:
            try:
                for update in self.telegram.call("getUpdates", offset=offset, timeout=5, allowed_updates=["message"]):
                    try:
                        self.handle(update)
                    except TelegramError as error:
                        if error.code != 403:
                            raise
                    offset = update["update_id"] + 1
            except TelegramError as error:
                if error.code in (401, 404, 409):
                    raise
                time.sleep(max(3, error.retry_after))
            except psycopg.Error:
                logging.warning("PostgreSQL недоступен. Повтор подключения.")
                time.sleep(5)


class Ilfa:
    def __init__(self, dsn):
        self.dsn = dsn

    def connect(self):
        return psycopg.connect(self.dsn, connect_timeout=5, options="-c default_transaction_read_only=on")

    def find(self, name):
        with self.connect() as db:
            return db.execute(
                """SELECT d.patient_id FROM ilfa.demo_patients d
                   JOIN ilfa.patients p USING (patient_id)
                   WHERE p.full_name_norm = %s""",
                (name,),
            ).fetchone()

    def latest(self, patient_ids):
        with self.connect() as db:
            return db.execute(
                """SELECT DISTINCT ON (c.patient_id) c.patient_id, c.msg_id, c.demo_approved_at
                   FROM ilfa.communications_cache c
                   JOIN ilfa.demo_patients d USING (patient_id)
                   WHERE c.patient_id = ANY(%s) AND c.demo_approved_at IS NOT NULL
                   ORDER BY c.patient_id, c.demo_approved_at DESC, c.msg_id DESC""",
                (patient_ids,),
            ).fetchall()

    def check(self):
        self.find("Демо пациент 1")
        self.latest([])

    def clinic(self):
        with self.connect() as db:
            return db.execute("""SELECT clinic_name, clinic_address, clinic_phone, booking_url
                                 FROM ilfa.clinic_settings WHERE singleton""").fetchone()

    def visits(self, patients):
        with self.connect() as db:
            return recent_visits(db, patients, demo_only=True)

    def appointment_requests(self, since):
        with self.connect() as db:
            return db.execute(
                """SELECT a.patient_id, a.requested_at FROM ilfa.demo_appointment_requests a
                   JOIN ilfa.demo_patients USING (patient_id)
                   WHERE a.requested_at >= %s::timestamptz ORDER BY a.requested_at""", (since,)
            ).fetchall()


class Bot:
    def __init__(self, telegram, ilfa, state, admin_id=None):
        self.telegram = telegram
        self.ilfa = ilfa
        self.state = state
        self.admin_id = admin_id
        self.admin_retry_at = 0
        state.executescript("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                chat_id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL, name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS delivered (
                chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, approved_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, message_id, approved_at)
            );
            CREATE TABLE IF NOT EXISTS visitors (
                number INTEGER PRIMARY KEY, chat_id INTEGER UNIQUE NOT NULL,
                first_seen TEXT, pending INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS family_children (
                chat_id INTEGER NOT NULL, patient_id INTEGER NOT NULL, name TEXT NOT NULL,
                PRIMARY KEY (chat_id, patient_id)
            );
            CREATE TABLE IF NOT EXISTS first_connections (
                chat_id INTEGER PRIMARY KEY, profile TEXT NOT NULL, pending INTEGER NOT NULL
            );
            INSERT OR IGNORE INTO first_connections SELECT chat_id, name, 0 FROM subscriptions;
            INSERT OR IGNORE INTO first_connections SELECT chat_id, name, 0 FROM family_children;
            INSERT OR IGNORE INTO first_connections SELECT chat_id, '', 0 FROM delivered;
            CREATE TABLE IF NOT EXISTS appointment_monitor (
                singleton INTEGER PRIMARY KEY, since TEXT NOT NULL
            );
            INSERT OR IGNORE INTO appointment_monitor VALUES (1, strftime('%Y-%m-%dT%H:%M:%fZ','now'));
            CREATE TABLE IF NOT EXISTS appointment_delivery (
                chat_id INTEGER, patient_id INTEGER, requested_at TEXT, role TEXT,
                PRIMARY KEY (chat_id, patient_id, requested_at, role)
            );
            CREATE VIEW IF NOT EXISTS recipients AS
                SELECT chat_id, patient_id, name, 1 AS child FROM family_children
                UNION ALL
                SELECT s.chat_id, s.patient_id, s.name, 0 FROM subscriptions s
                WHERE NOT EXISTS (SELECT 1 FROM family_children f
                                  WHERE f.chat_id=s.chat_id AND f.patient_id=s.patient_id);
            INSERT OR IGNORE INTO visitors (chat_id)
                SELECT chat_id FROM subscriptions UNION SELECT chat_id FROM delivered;
        """)

    def handle(self, update):
        message = update.get("message", {})
        chat = message.get("chat", {})
        if chat.get("type") != "private" or not isinstance(message.get("text"), str):
            return
        chat_id = chat["id"]
        text = " ".join(message["text"].split())
        command, _, argument = text.partition(" ")
        command = command.split("@", 1)[0].lower()
        if chat_id == self.admin_id and (command == "/admin" or text == ADMIN_PANEL):
            total, active = self.state.execute(
                """SELECT count(*), count(s.chat_id) FROM visitors v
                   LEFT JOIN (SELECT DISTINCT chat_id FROM recipients) s USING (chat_id)
                   WHERE v.chat_id != ?""", (chat_id,)
            ).fetchone()
            self.telegram.send(chat_id, card("Обзор бота «Ильфа»", f"Посетили бот: {total}\nВключили напоминания: {active}"), ADMIN_MENU)
            return
        if command == "/id":
            self.telegram.send(chat_id, card("Номер личного чата", str(chat_id)))
            return
        if chat_id != self.admin_id:
            with self.state:
                self.state.execute(
                    """INSERT OR IGNORE INTO visitors(chat_id, first_seen, pending)
                       VALUES (?, datetime('now', '+3 hours'), ?)""",
                    (chat_id, int(self.admin_id is not None)),
                )
        if command == "/start" or text in HOME_LABELS:
            linked = self.state.execute("SELECT 1 FROM recipients WHERE chat_id=? LIMIT 1", (chat_id,)).fetchone()
            status = "Демо-напоминания включены." if linked else "Подключите демопрофиль, чтобы попробовать напоминания."
            menu = ADMIN_MENU if chat_id == self.admin_id else MENU
            if not linked:
                menu = {**menu, "keyboard": [*menu["keyboard"], [{"text": DEMO_PROFILES}]]}
            self.telegram.send(chat_id, card("Ильфа · демо-кабинет", status, "Что хотите сделать?"), menu)
            return
        selected = next((name for name in CHILDREN if name.casefold() == text.casefold()), None)
        if text == PROFILE:
            profiles = self.profiles(chat_id)
            title = "Подключены: " + ", ".join(profiles.values()) if profiles else "Демопрофиль пока не подключён."
            actions = (VISITS, DEMO_PROFILES, FAMILY, TEST_NOTICE, TURN_OFF) if profiles else (DEMO_PROFILES, FAMILY)
            self.telegram.send(chat_id, card("Мой профиль", title), choices(*actions))
            return
        if text == DEMO_PROFILES:
            self.telegram.send(chat_id, card("Выбор демопрофиля", PROFILE_HELP), choices(CONNECT_DEMO, OTHER_PROFILE, PROFILE))
            return
        if text == SHOW_HELP or command == "/help":
            self.telegram.send(chat_id, card("Помощь", HELP), choices(PROFILE, CONTACTS))
            return
        if text in BOOK_LABELS or text in CONTACT_LABELS or text == CLINIC:
            name, address, phone, url = self.ilfa.clinic() or ("Ильфа", None, None, None)
            if text in BOOK_LABELS:
                reply, menu = booking_reply(name, url, phone)
            else:
                reply, menu = contacts_text(name, address, phone), choices(BOOK)
            self.telegram.send(chat_id, reply, menu)
            return
        if text in VISIT_LABELS:
            profiles = self.profiles(chat_id)
            if profiles:
                reply = visit_history(self.ilfa.visits(list(profiles)), profiles)
            else:
                reply = card("История визитов", "Подключите демопрофиль или выберите ребёнка в разделе «Моя семья».")
            self.telegram.send(chat_id, reply, choices(BOOK, PROFILE) if profiles else choices(DEMO_PROFILES))
            return
        if text == FAMILY or command == "/family":
            names = self.state.execute("SELECT name FROM family_children WHERE chat_id=? ORDER BY name", (chat_id,)).fetchall()
            connected = ", ".join(row[0] for row in names) or "пока никто"
            linked = {row[0] for row in names}
            actions = [f"Убрать · {name}" if name in linked else name for name in CHILDREN]
            self.telegram.send(chat_id, card("Моя семья · демо", f"Подключены: {connected}.",
                               "Выберите ребёнка для подключения. Кнопка «Убрать» отключит его напоминания в этом чате."), choices(*actions))
            return
        if text.startswith("Убрать · ") and text[9:] in CHILDREN:
            child_name = text[9:]
            with self.state:
                self.state.execute("DELETE FROM family_children WHERE chat_id=? AND name=?", (chat_id, child_name))
            self.telegram.send(chat_id, card("Семейная подписка отключена", child_name), choices(FAMILY, PROFILE))
            return
        if selected:
            patient = self.ilfa.find(CHILDREN[selected])
            if patient:
                with self.state:
                    self.state.execute("INSERT OR IGNORE INTO family_children VALUES (?, ?, ?)",
                                       (chat_id, patient[0], selected))
                    self.record_connection(chat_id, selected)
                reply = card("Семейная подписка подключена", selected,
                             "Напоминания будут приходить в этот чат.")
            else:
                reply = card("Демопрофиль недоступен", selected, "Выберите другой профиль или обратитесь в поддержку.")
        elif command == "/status" or text in (REMINDERS, STATUS, "📋 Моя подписка"):
            profiles = self.profiles(chat_id)
            if not profiles:
                self.telegram.send(chat_id, card("Мои напоминания", "Демо-напоминания отключены."), choices(DEMO_PROFILES, PROFILE))
                return
            latest = {pid: approved for pid, _, approved in self.ilfa.latest(list(profiles))}
            detail = "\n".join(f"{name} · {cabinet_date(latest[pid]) if pid in latest else 'пока без напоминаний'}"
                               for pid, name in profiles.items())
            self.telegram.send(chat_id, card("Мои напоминания · демо", detail), choices(BOOK, PROFILE))
            return
        elif text in (TURN_OFF, STOP):
            self.telegram.send(chat_id, card("Отключить напоминания?", "Подписки всех демопрофилей в этом чате будут отключены."),
                               choices(CONFIRM_STOP, PROFILE))
            return
        elif command == "/stop" or text == CONFIRM_STOP:
            with self.state:
                self.state.execute("DELETE FROM subscriptions WHERE chat_id = ?", (chat_id,))
                self.state.execute("DELETE FROM family_children WHERE chat_id = ?", (chat_id,))
            reply = card("Уведомления отключены", "Выбрать демопрофиль заново можно в «Моём профиле».")
        elif command == "/test" or text == TEST_NOTICE:
            self.telegram.send(chat_id, card("Тестовое уведомление", "Бот доставил сообщение в этот чат. Состояние подписки видно в «Моих напоминаниях»."),
                               choices(REMINDERS, PROFILE))
            return
        elif text == OTHER_PROFILE or (command == "/link" and not argument):
            self.telegram.send(chat_id, card("Другой демопрофиль", PROFILE_HELP), choices(DEMO_PROFILES, PROFILE))
            return
        elif command == "/link" or text == CONNECT_DEMO or DEMO_NAME.fullmatch(text):
            if text == CONNECT_DEMO:
                argument = "Демо 1"
            elif command != "/link":
                argument = text
            match = DEMO_NAME.fullmatch(argument)
            if not match:
                self.telegram.send(chat_id, card("Проверьте номер демопрофиля", PROFILE_HELP), choices(DEMO_PROFILES))
                return
            name = f"Демо пациент {match[1]}"
            patient = self.ilfa.find(name)
            if patient is None:
                reply = card("Демопрофиль не найден", "Проверьте номер профиля и попробуйте ещё раз.")
            else:
                with self.state:
                    self.state.execute(
                        """INSERT INTO subscriptions VALUES (?, ?, ?)
                           ON CONFLICT(chat_id) DO UPDATE SET patient_id=excluded.patient_id, name=excluded.name""",
                        (chat_id, patient[0], name),
                    )
                    self.record_connection(chat_id, name)
                reply = card("Демо-напоминания подключены", name, "Отправьте себе тестовое сообщение из «Моего профиля».")
        else:
            reply = card("Помощь", HELP)
        self.telegram.send(chat_id, reply)

    def profiles(self, chat_id):
        return dict(self.state.execute(
            "SELECT patient_id, name FROM recipients WHERE chat_id=? ORDER BY name", (chat_id,)
        ))

    def notify(self):
        subscriptions = self.state.execute("SELECT chat_id, patient_id, name, child FROM recipients").fetchall()
        if not subscriptions:
            return
        latest = {patient: (message, approved.isoformat())
                  for patient, message, approved in self.ilfa.latest(sorted({row[1] for row in subscriptions}))}
        blocked = set()
        for chat_id, patient, name, child in subscriptions:
            if chat_id in blocked or patient not in latest:
                continue
            delivery = (chat_id, *latest[patient])
            if self.state.execute("SELECT 1 FROM delivered WHERE (chat_id, message_id, approved_at) = (?, ?, ?)",
                                  delivery).fetchone():
                continue
            try:
                self.telegram.send(chat_id, card("Новое напоминание · демо", name if child else "", NOTICE), menu=None)
            except TelegramError as error:
                if error.code != 403:
                    raise
                with self.state:
                    self.state.execute("DELETE FROM subscriptions WHERE chat_id = ?", (chat_id,))
                    self.state.execute("DELETE FROM family_children WHERE chat_id = ?", (chat_id,))
                blocked.add(chat_id)
            else:
                with self.state:
                    self.state.execute("INSERT INTO delivered VALUES (?, ?, ?)", delivery)

    def run(self):
        offset = None
        while True:
            try:
                params = {"timeout": 5, "allowed_updates": ["message"]}
                if offset is not None:
                    params["offset"] = offset
                for update in self.telegram.call("getUpdates", **params):
                    try:
                        self.handle(update)
                    except TelegramError as error:
                        if error.code != 403:
                            raise
                    offset = update["update_id"] + 1
                self.notify_admin()
                self.notify()
                self.notify_appointments()
            except TelegramError as error:
                if error.code in (401, 404, 409):
                    raise
                logging.warning("%s. Повтор подключения.", error)
                time.sleep(max(3, error.retry_after))
            except psycopg.Error:
                logging.warning("PostgreSQL недоступен. Повтор подключения.")
                time.sleep(5)

    def notify_appointments(self):
        since, = self.state.execute("SELECT since FROM appointment_monitor WHERE singleton=1").fetchone()
        for patient, requested in self.ilfa.appointment_requests(since):
            recipients = [(chat, "patient", card("Заявка на приём · демо", name, "Заявка получена. Дата и время приёма ещё не назначены."))
                          for chat, name in self.state.execute(
                              "SELECT chat_id, name FROM recipients WHERE patient_id=?", (patient,))]
            if self.admin_id:
                recipients.append((self.admin_id, "admin", card("Новая заявка на приём · демо", f"Профиль №{patient}")))
            for chat, role, text in recipients:
                key = (chat, patient, requested.isoformat(), role)
                if self.state.execute("SELECT 1 FROM appointment_delivery WHERE (chat_id,patient_id,requested_at,role)=(?,?,?,?)", key).fetchone():
                    continue
                try:
                    self.telegram.send(chat, text, ADMIN_MENU if role == "admin" else None)
                except TelegramError as error:
                    if error.code != 403:
                        raise
                with self.state:
                    self.state.execute("INSERT OR IGNORE INTO appointment_delivery VALUES (?,?,?,?)", key)

    def record_connection(self, chat_id, profile):
        self.state.execute("INSERT OR IGNORE INTO first_connections VALUES (?, ?, ?)",
                           (chat_id, profile, int(chat_id != self.admin_id)))

    def notify_admin(self):
        if not self.admin_id or time.monotonic() < self.admin_retry_at:
            return
        rows = self.state.execute(
            """SELECT v.number, v.first_seen, (SELECT group_concat(r.name, ', ')
               FROM recipients r WHERE r.chat_id=v.chat_id) FROM visitors v
               WHERE v.pending = 1 AND v.chat_id != ? ORDER BY v.number LIMIT 5""",
            (self.admin_id,),
        ).fetchall()
        for number, seen, profile in rows:
            reply = card("Новый посетитель · демо", f"Посетитель №{number}\nПервое обращение: {seen[:16]} МСК",
                         f"Напоминания: {profile or 'пока не подключены'}")
            try:
                self.telegram.send(self.admin_id, reply, ADMIN_MENU)
            except TelegramError as error:
                self.admin_retry_at = time.monotonic() + max(30, error.retry_after)
                logging.warning("Уведомление ответственному ожидает доставки (%s).", error.code)
                return
            with self.state:
                self.state.execute("UPDATE visitors SET pending = 0 WHERE number = ?", (number,))
        connections = self.state.execute(
            """SELECT c.chat_id, v.number, c.profile FROM first_connections c
               JOIN visitors v USING (chat_id) WHERE c.pending=1 AND c.chat_id!=?
               ORDER BY v.number LIMIT 5""", (self.admin_id,)
        ).fetchall()
        for chat_id, number, profile in connections:
            try:
                self.telegram.send(self.admin_id, card("Подключение напоминаний · демо",
                                   f"Посетитель №{number}\nПрофиль: {profile}"), ADMIN_MENU)
            except TelegramError as error:
                self.admin_retry_at = time.monotonic() + max(30, error.retry_after)
                return
            with self.state:
                self.state.execute("UPDATE first_connections SET pending=0 WHERE chat_id=?", (chat_id,))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    token = os.getenv("ILFA_TELEGRAM_TOKEN", "")
    dsn = os.getenv("ILFA_BOT_DSN", "")
    admin = os.getenv("ILFA_BOT_ADMIN_CHAT_ID", "").strip()
    if admin and not re.fullmatch(r"[1-9][0-9]{0,15}", admin):
        raise SystemExit("Укажите числовой номер личного чата в ILFA_BOT_ADMIN_CHAT_ID.")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) or not dsn:
        raise SystemExit("Задайте ILFA_TELEGRAM_TOKEN и ILFA_BOT_DSN.")
    ilfa = Ilfa(dsn)
    telegram = Telegram(token)
    try:
        mode = os.getenv("ILFA_TELEGRAM_MODE", "clinic").strip().lower()
        if mode not in ("clinic", "demo"):
            raise SystemExit("ILFA_TELEGRAM_MODE must be clinic or demo.")
        if mode == "clinic":
            info = telegram.call("getMe")
            if telegram.call("getWebhookInfo").get("url"):
                raise SystemExit("Для этого токена активен webhook.")
            telegram.call("setMyCommands", scope={"type": "all_private_chats"}, commands=[
                {"command": "start", "description": "Открыть личный кабинет"},
                {"command": "agree", "description": "Подтвердить подключение после отправки номера"},
                {"command": "id", "description": "Показать Telegram ID"},
                {"command": "status", "description": "Проверить подключение"},
                {"command": "stop", "description": "Отключить напоминания"},
            ])
            logging.info("Бот клиники @%s запущен.", info["username"])
            ClinicBot(telegram, dsn).run()
            return
        ilfa.check()
        info = telegram.call("getMe")
        if telegram.call("getWebhookInfo").get("url"):
            raise SystemExit("Для этого токена активен webhook. Используйте отдельного демобота.")
        try:
            telegram.call("setMyCommands", commands=COMMANDS, scope={"type": "all_private_chats"})
        except TelegramError as error:
            logging.warning("Меню команд Telegram не обновилось (%s). Кнопки в чате доступны.", error)
        state_dir = Path(os.environ.get("ILFA_BOT_STATE_DIR") or Path(__file__).parent)
        state_file = state_dir / f"state-{info['id']}.sqlite3"
        logging.info("Бот @%s подключён к Ильфе.", info["username"])
        with sqlite3.connect(state_file) as state:
            Bot(telegram, ilfa, state, int(admin) if admin else None).run()
    except (TelegramError, psycopg.Error, sqlite3.Error) as error:
        detail = str(error) if isinstance(error, TelegramError) else type(error).__name__
        raise SystemExit(f"Не удалось запустить или продолжить работу бота ({detail}).") from None
    except KeyboardInterrupt:
        logging.info("Бот остановлен.")


if __name__ == "__main__":
    main()
