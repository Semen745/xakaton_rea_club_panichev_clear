"""Telegram notifications for the fictional profiles in an ILFA build."""

import json
import logging
import os
from pathlib import Path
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
VISITS = "🗓 Последние визиты"
HOME = "🏠 Главное меню"
BOOK = "📅 Запись на приём"
CONTACTS = "📍 Адрес и телефон"
FAQ = {
    "Как добавить ребёнка?": "Откройте «Моя семья» и нажмите на имя. Для второго ребёнка повторите этот шаг.",
    "Где моё напоминание?": "В «Моих уведомлениях» проверьте подключённый профиль. Напоминание появится после одобрения в Ильфе. Кнопка «Проверить уведомления» пришлёт пример сразу.",
    "Как связаться с поддержкой?": "По вопросам работы бота напишите @titooooo07.",
}

MENU = {
    "keyboard": [
        [{"text": CONNECT_DEMO}, {"text": OTHER_PROFILE}],
        [{"text": FAMILY}, {"text": VISITS}],
        [{"text": CLINIC}],
        [{"text": TEST_NOTICE}],
        [{"text": STATUS}, {"text": STOP}],
        [{"text": SHOW_HELP}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
    "input_field_placeholder": "Выберите действие или напишите «Демо 2»",
}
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
    return {**MENU, "keyboard": [[{"text": label}] for label in (*labels, HOME)]}


def public_link(value):
    try:
        parsed = urlsplit(value or "")
        host = parsed.hostname or ""
        if parsed.scheme == "https" and "." in host and not host.endswith(".invalid") and not parsed.username:
            return value
    except ValueError:
        pass
    return ""

HELP = (
    "Это демобот «Ильфы». Нажмите «Подключить Демо 1», затем «Проверить уведомления».\n\n"
    "Для другого номера нажмите «Другой профиль». «Мои уведомления» показывает текущий профиль. "
    "«Отключить» останавливает напоминания. Если кнопки скрыты, откройте клавиатуру "
    "бота рядом с полем ввода или отправьте /start.\n\n"
    "Для напоминаний о детях выберите «Моя семья».\n\nНужна помощь с ботом? Напишите @titooooo07."
)
PROFILE_HELP = "Напишите название из «Ильфы», например «Демо 2». Можно выбрать только вымышленный профиль."
TEST_MESSAGE = "✅ Проверка прошла. Так в этом чате будут появляться уведомления от «Ильфы»."
WELCOME = (
    "Здравствуйте! Это бот стоматологической клиники «Ильфа».\n\n"
    "🏥 Клиника и запись — адрес, телефон и онлайн-запись на сайте.\n"
    "👨‍👩‍👧 Моя семья — напоминания на примере вымышленных детских профилей.\n\n"
    "Выберите нужный раздел в меню ниже."
)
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

    def send(self, chat_id, text, menu=MENU):
        self.call("sendMessage", chat_id=chat_id, text=text, reply_markup=menu)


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
        menu = {"keyboard": [[{"text": "Поделиться телефоном", "request_contact": True}],
                             [{"text": "Контакты"}, {"text": "Записаться"}]], "resize_keyboard": True}
        with self.connection() as db:
            address, phone, booking, support, privacy = db.execute(
                """SELECT clinic_address,clinic_phone,booking_url,support_contact,privacy_policy_url
                   FROM ilfa.clinic_settings WHERE singleton""").fetchone()
            subscription = db.execute("""SELECT c.patient_id,
                    (%s OR (c.consent_pdn AND c.consent_marketing AND %s)
                      OR (p.identity_source='telegram-link-test' AND p.patient_id::text=ANY(%s))) AS can_view
                FROM ilfa.patient_contacts_private c
                JOIN ilfa.patients p USING(patient_id)
                WHERE c.id_telegram=%s AND (NOT p.is_demo OR %s)
                AND c.tg_bot_started AND c.telegram_status='ACTIVE' AND c.telegram_consent_given
                AND NOT 'telegram'=ANY(c.opt_out_channels)""",
                                 (test_build, self.policy_ready(privacy), self.test_patient_ids, chat_id, test_build)).fetchone()
            patient = subscription[:1] if subscription and subscription[1] and not neutral else None
            if subscription and not patient:
                menu["keyboard"] = [menu["keyboard"][1], [{"text": "/stop"}]]
            if patient:
                menu["keyboard"] = self.connected_keyboard(menu["keyboard"][1])
            if command == "/stop":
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
                menu = {"remove_keyboard": True}
                text = "Напоминания отключены."
            elif command in ("/agree", "/decline") or input_text in (self.AGREE_BUTTON, self.DECLINE_BUTTON):
                accepted = command == "/agree" or input_text == self.AGREE_BUTTON
                db.execute("SELECT pg_advisory_xact_lock(%s)", (chat_id,))
                pending = db.execute("""SELECT token_hash FROM ilfa.tg_link_tokens
                    WHERE chat_id=%s AND method='phone_share' AND used_at IS NULL AND expires_at>now()
                    ORDER BY expires_at DESC, token_hash LIMIT 1""", (chat_id,)).fetchone()
                if len(parts) > 1 and command in ("/agree", "/decline"):
                    text = "Используйте кнопки бота или команду без кода."
                elif pending:
                    text = self.finish(db, chat_id, pending[0], accepted)
                    if text == "Напоминания подключены." and not subscription:
                        clinic_buttons = menu["keyboard"][1]
                        menu["keyboard"] = (self.connected_keyboard(clinic_buttons) if test_build and not neutral
                                            else [clinic_buttons, [{"text": "/stop"}]])
                elif subscription and accepted:
                    text = "Напоминания уже подключены."
                else:
                    text = "Нажмите «Поделиться телефоном» и подтвердите подключение."
            elif message.get("contact"):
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
                    text = "Попросите сотрудника клиники проверить номер в карточке."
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
                    text = self.phone_consent(privacy, is_test and not neutral,
                                              not neutral and clinic_consent and self.policy_ready(privacy))
            elif command == "/id":
                text = f"Ваш Telegram ID: {chat_id}."
            elif command == "/status":
                text = "Напоминания подключены." if subscription else "Напоминания не подключены."
            elif parts and message["text"] == "Контакты":
                text = "\n".join(value for value in (address, phone, support) if value) or "Контакты уточняются."
            elif parts and message["text"] == "Записаться":
                text = public_link(booking) or phone or "Запись уточняется в регистратуре."
            elif patient and parts and message["text"] == "История визитов":
                dates = db.execute("""SELECT DISTINCT visit_date FROM ilfa.visits WHERE patient_id=%s
                                      AND visit_date<=CURRENT_DATE ORDER BY visit_date DESC LIMIT 5""", patient).fetchall()
                text = "\n".join(f"{row[0]:%d.%m.%Y}" for row in dates) or "Прошедших визитов пока нет."
            elif patient and parts and message["text"] == "Рекомендованный шаг":
                row = db.execute("SELECT next_best_service FROM ilfa.patient_analytics_mart WHERE patient_id=%s", patient).fetchone()
                text = (row[0] if row and row[0] else "Уточните следующий шаг в клинике.")
                if public_link(booking):
                    text += "\n" + booking
            else:
                text = ("Здравствуйте! Выберите раздел в меню." if subscription else
                        "Здравствуйте! Нажмите «Поделиться телефоном», чтобы подключить напоминания.")
        self.telegram.call("sendMessage", chat_id=chat_id, text=text, reply_markup=menu)

    @staticmethod
    def connected_keyboard(clinic_buttons):
        return [[{"text": "История визитов"}, {"text": "Рекомендованный шаг"}],
                clinic_buttons, [{"text": "/stop"}]]

    @staticmethod
    def expire_phone_requests(db, chat_id):
        db.execute("""UPDATE ilfa.tg_link_tokens SET expires_at=now()
            WHERE chat_id=%s AND method='phone_share' AND used_at IS NULL AND expires_at>now()""",
                   (chat_id,))

    @staticmethod
    def policy_ready(privacy):
        if not public_link(privacy):
            return False
        host = urlsplit(privacy).hostname
        return (host not in ("example.com", "example.org", "example.net")
                and not host.endswith((".example", ".invalid", ".test", ".localhost", ".local")))

    @staticmethod
    def phone_consent(privacy, is_test, can_view):
        if is_test:
            return ("Номер подтверждён. Подключить тестовые напоминания в этом чате? "
                    "Их можно отключить командой /stop.")
        if not can_view:
            return ("Номер подтверждён. Нажмите «Подключить напоминания», чтобы разрешить "
                    "сохранить привязку этого Telegram-чата и присылать общие уведомления клиники. "
                    "Сведения о визитах и лечении в таких уведомлениях не указываются. "
                    "Чтобы отключить уведомления, отправьте /stop.")
        return ("Номер подтверждён. Нажмите «Подключить напоминания», чтобы разрешить "
                "клинике использовать ваш Telegram ID для отправки писем и напоминаний в этот чат. "
                "Их можно отключить командой /stop. "
                f"Политика обработки данных: {privacy}")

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
            return "Поделитесь телефоном заново и подтвердите подключение."
        patient, method = row
        if method == "phone_share":
            self.expire_phone_requests(db, chat_id)
        if not accepted:
            return "Напоминания не подключены."
        existing = db.execute("SELECT patient_id FROM ilfa.patient_contacts_private WHERE id_telegram=%s", (chat_id,)).fetchone()
        if existing and existing[0] != patient:
            return "Этот чат уже привязан. Обратитесь в клинику."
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
            return "Не удалось связать этот чат с проверенным номером. Поделитесь телефоном заново."
        db.execute("""INSERT INTO ilfa.telegram_consent_log(patient_id,telegram_chat_id,action,consent_version,link_method)
            VALUES (%s,%s,'GRANTED',%s,%s)""", (patient, chat_id, self.consent_version, method))
        return "Напоминания подключены."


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
            return db.execute(
                """SELECT patient_id, visit_date FROM ilfa.visits JOIN ilfa.demo_patients USING (patient_id)
                   WHERE patient_id = ANY(%s) AND visit_date <= CURRENT_DATE
                   ORDER BY visit_date DESC, visit_id DESC LIMIT 5""", (patients,),
            ).fetchall()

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
            self.telegram.send(chat_id, f"Обзор бота «Ильфа»\n\nПосетили бот · {total}\n"
                               f"Включили напоминания · {active}", ADMIN_MENU)
            return
        if command == "/id":
            self.telegram.send(chat_id, f"Номер вашего личного чата: {chat_id}")
            return
        if chat_id != self.admin_id:
            with self.state:
                self.state.execute(
                    """INSERT OR IGNORE INTO visitors(chat_id, first_seen, pending)
                       VALUES (?, datetime('now', '+3 hours'), ?)""",
                    (chat_id, int(self.admin_id is not None)),
                )
        if command == "/start":
            names = self.state.execute(
                "SELECT name FROM recipients WHERE chat_id=? ORDER BY name", (chat_id,)
            ).fetchall()
            summary = "\n\n🔔 Напоминания включены: " + ", ".join(row[0] for row in names) if names else ""
            self.telegram.send(chat_id, WELCOME + summary, ADMIN_MENU if chat_id == self.admin_id else MENU)
            return
        selected = next((name for name in CHILDREN if name.casefold() == text.casefold()), None)
        if text == HOME:
            self.telegram.send(chat_id, "Главное меню · выберите действие ниже.", ADMIN_MENU if chat_id == self.admin_id else MENU)
            return
        if text == SHOW_HELP or command == "/help" or text in FAQ:
            self.telegram.send(chat_id, FAQ.get(text, HELP), choices(*FAQ))
            return
        if text == CLINIC:
            self.telegram.send(chat_id, "Клиника · что вы хотите узнать?", choices(BOOK, CONTACTS))
            return
        if text in (BOOK, CONTACTS):
            name, address, phone, url = self.ilfa.clinic() or ("Ильфа", None, None, None)
            if text == BOOK:
                link = public_link(url)
                detail = (f"Выберите время на странице записи клиники:\n{link}" if link else
                          f"Запись через регистратуру · {phone}" if phone else
                          "Клиника пока не указала ссылку для записи или телефон регистратуры.")
            else:
                detail = f"Адрес · {address or 'пока не указан'}\nРегистратура · {phone or 'номер пока не указан'}"
            self.telegram.send(chat_id, f"{name}\n\n{detail}", choices(BOOK, CONTACTS))
            return
        if text == VISITS:
            profiles = dict(self.state.execute("SELECT patient_id, name FROM recipients WHERE chat_id=?", (chat_id,)))
            if profiles:
                rows = self.ilfa.visits(list(profiles))
                detail = "\n".join(f"{day:%d.%m.%Y} · {profiles[patient]}" for patient, day in rows)
                reply = "Последние визиты · демо\n\n" + (detail or "У подключённых профилей пока нет прошедших визитов.")
            else:
                reply = "Для истории визитов подключите демопрофиль или выберите ребёнка в разделе «Моя семья»."
            self.telegram.send(chat_id, reply)
            return
        if text == FAMILY or command == "/family":
            names = self.state.execute("SELECT name FROM family_children WHERE chat_id=? ORDER BY name", (chat_id,)).fetchall()
            connected = ", ".join(row[0] for row in names) or "пока никто"
            linked = {row[0] for row in names}
            actions = [f"Убрать · {name}" if name in linked else name for name in CHILDREN]
            self.telegram.send(chat_id, f"Моя семья · демо\n\nПодключены: {connected}.\n\n"
                               "Выберите ребёнка, чтобы подключить напоминания. "
                               "Кнопка «Убрать» отключает семейную привязку в этом чате.", choices(*actions))
            return
        if text.startswith("Убрать · ") and text[9:] in CHILDREN:
            child_name = text[9:]
            with self.state:
                self.state.execute("DELETE FROM family_children WHERE chat_id=? AND name=?", (chat_id, child_name))
            self.telegram.send(chat_id, f"{child_name} · семейная привязка отключена в этом чате.")
            return
        if selected:
            patient = self.ilfa.find(CHILDREN[selected])
            if patient:
                with self.state:
                    self.state.execute("INSERT OR IGNORE INTO family_children VALUES (?, ?, ?)",
                                       (chat_id, patient[0], selected))
                    self.record_connection(chat_id, selected)
                reply = (f"🔔 {selected}\nОдобренные напоминания для этого ребёнка придут сюда. "
                         "Чтобы добавить ещё одного, снова откройте «Моя семья».")
            else:
                reply = f"Демопрофиль для «{selected}» пока не загружен в Ильфу. Обратитесь к @titooooo07."
        elif command == "/status" or text in (STATUS, "📋 Моя подписка"):
            row = self.state.execute("SELECT name FROM subscriptions WHERE chat_id = ?", (chat_id,)).fetchone()
            if row:
                reply = (f"🔔 Уведомления включены для профиля «{row[0]}».\n\n"
                         "Нажмите «📩 Проверить уведомления», чтобы получить пример, "
                         "или «🔕 Отключить», чтобы остановить напоминания.")
            else:
                reply = "Уведомления отключены. Нажмите «🔔 Подключить Демо 1», чтобы их включить."
            children = self.state.execute("SELECT name FROM family_children WHERE chat_id=? ORDER BY name", (chat_id,)).fetchall()
            if children:
                reply = (reply + "\n\n" if row else "") + "Напоминания о детях включены\n" + "\n".join("• " + r[0] for r in children)
        elif command == "/stop" or text == STOP:
            with self.state:
                self.state.execute("DELETE FROM subscriptions WHERE chat_id = ?", (chat_id,))
                self.state.execute("DELETE FROM family_children WHERE chat_id = ?", (chat_id,))
            reply = "Уведомления отключены."
        elif command == "/test" or text == TEST_NOTICE:
            reply = TEST_MESSAGE
        elif text == OTHER_PROFILE or (command == "/link" and not argument):
            reply = PROFILE_HELP
        elif command == "/link" or text == CONNECT_DEMO or DEMO_NAME.fullmatch(text):
            if text == CONNECT_DEMO:
                argument = "Демо 1"
            elif command != "/link":
                argument = text
            match = DEMO_NAME.fullmatch(argument)
            if not match:
                self.telegram.send(chat_id, PROFILE_HELP)
                return
            name = f"Демо пациент {match[1]}"
            patient = self.ilfa.find(name)
            if patient is None:
                reply = "Такого демопрофиля нет в подключённой базе. Проверьте номер в Ильфе."
            else:
                with self.state:
                    self.state.execute(
                        """INSERT INTO subscriptions VALUES (?, ?, ?)
                           ON CONFLICT(chat_id) DO UPDATE SET patient_id=excluded.patient_id, name=excluded.name""",
                        (chat_id, patient[0], name),
                    )
                    self.record_connection(chat_id, name)
                reply = f"Уведомления включены для «{name}». Чтобы попробовать, нажмите «Проверить уведомления»."
        else:
            reply = HELP
        self.telegram.send(chat_id, reply)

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
                self.telegram.send(chat_id, f"Напоминание о ребёнке\n\n{name}\n{NOTICE}" if child else NOTICE)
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
            recipients = [(chat, "patient", f"Демозаявка принята · {name}\nДата и время приёма ещё не назначены.")
                          for chat, name in self.state.execute(
                              "SELECT chat_id, name FROM recipients WHERE patient_id=?", (patient,))]
            if self.admin_id:
                recipients.append((self.admin_id, "admin", f"Новая демозаявка на приём · профиль №{patient}."))
            for chat, role, text in recipients:
                key = (chat, patient, requested.isoformat(), role)
                if self.state.execute("SELECT 1 FROM appointment_delivery WHERE (chat_id,patient_id,requested_at,role)=(?,?,?,?)", key).fetchone():
                    continue
                try:
                    self.telegram.send(chat, text, ADMIN_MENU if role == "admin" else MENU)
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
            reply = (f"Новый посетитель · №{number}\n\n"
                     f"Первое обращение · {seen[:16]} МСК\n"
                     f"Напоминания · {profile or 'пока не подключены'}")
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
                self.telegram.send(self.admin_id, f"🔔 Подключился новый пользователь · №{number}\n"
                                   f"Включены напоминания для «{profile}».", ADMIN_MENU)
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
                {"command": "start", "description": "Подключить напоминания"},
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
