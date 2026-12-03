from datetime import date, datetime, timezone
import os
import sqlite3
import unittest
from unittest.mock import patch

import psycopg

from bot import (
    BOOK, CONFIRM_STOP, CONNECT, CONTACTS, DEMO_PROFILES, FAMILY, HOME, NEXT_STEP, PROFILE, REMINDERS,
    SHARE_CONTACT, TEST_NOTICE, TURN_OFF, VISITS, Bot, ClinicBot, Telegram,
)


def buttons(reply):
    return [button["text"] for row in reply.get("reply_markup", {}).get("keyboard", []) for button in row]


class RecordedTelegram(Telegram):
    def __init__(self):
        self.replies = []

    def call(self, method, **params):
        if method != "sendMessage":
            raise AssertionError(method)
        self.replies.append(params)


class CabinetChecks(unittest.TestCase):
    def send(self, bot, text="", chat_id=101, **fields):
        count = len(bot.telegram.replies)
        bot.handle({"message": {"chat": {"type": "private", "id": chat_id}, "text": text, **fields}})
        self.assertEqual(len(bot.telegram.replies), count + 1)
        reply = bot.telegram.replies[-1]
        self.assertEqual(reply["parse_mode"], "HTML")
        self.assertRegex(reply["text"], r"^<b>[^<]+</b>(?:\n\n|$)")
        return reply


class DemoChecks(CabinetChecks):
    def setUp(self):
        state = sqlite3.connect(":memory:")
        self.addCleanup(state.close)
        self.bot = Bot(RecordedTelegram(), self, state, admin_id=222)

    def clinic(self):
        return "Тестовая клиника", "Тестовый адрес", "+70000000001", "https://clinic-demo.ru/book"

    def find(self, name):
        return {"Демо пациент 1": (1,), "Демо пациент 2": (2,)}.get(name)

    def latest(self, patients):
        return [(1, 21, datetime(2026, 9, 30, 22, tzinfo=timezone.utc))] if 1 in patients else []

    def visits(self, patients):
        from datetime import date
        return [(pid, date(2026, 9, 18), None, ["Профгигиена"]) for pid in patients]

    def test_guest_booking_and_directions(self):
        reply = self.send(self.bot, "/start")
        self.assertEqual(buttons(reply), [BOOK, REMINDERS, PROFILE, CONTACTS, DEMO_PROFILES])
        reply = self.send(self.bot, BOOK)
        self.assertEqual(reply["reply_markup"]["inline_keyboard"][0][0]["url"], "https://clinic-demo.ru/book")
        reply = self.send(self.bot, CONTACTS)
        self.assertIn("Тестовый адрес", reply["text"])
        self.assertIn("https://ilfa-dent.ru/", reply["text"])
        self.assertIn(HOME, buttons(reply))

    def test_profile_family_reminders_and_stop(self):
        self.assertIn(DEMO_PROFILES, buttons(self.send(self.bot, PROFILE)))
        self.send(self.bot, "/link Демо 1")
        self.assertIn(TEST_NOTICE, buttons(self.send(self.bot, PROFILE)))
        reply = self.send(self.bot, FAMILY)
        self.assertIn("Соколов Илья", buttons(reply))
        self.send(self.bot, "Соколов Илья")
        self.assertIn("18.09.2026", self.send(self.bot, VISITS)["text"])
        reply = self.send(self.bot, REMINDERS)
        self.assertIn("Демо пациент 1 · 01.10.2026", reply["text"])
        self.assertIn("Соколов Илья · пока без напоминаний", reply["text"])
        self.assertIn("отключены", self.send(self.bot, REMINDERS, chat_id=303)["text"])
        self.assertIn(CONFIRM_STOP, buttons(self.send(self.bot, TURN_OFF)))
        self.assertEqual(len(self.bot.profiles(101)), 2)
        self.send(self.bot, CONFIRM_STOP)
        self.assertFalse(self.bot.profiles(101))

    def test_background_reminder_does_not_replace_active_keyboard(self):
        self.send(self.bot, "/link Демо 1")
        self.bot.notify()
        self.assertNotIn("reply_markup", self.bot.telegram.replies[-1])
        self.assertIn("<b>Новое напоминание · демо</b>", self.bot.telegram.replies[-1]["text"])
        count = len(self.bot.telegram.replies)
        self.bot.notify()
        self.assertEqual(len(self.bot.telegram.replies), count)


@unittest.skipUnless(os.getenv("ILFA_BOT_TEST_DSN"), "Requires an initialized disposable PostgreSQL database")
class ClinicChecks(CabinetChecks):
    def setUp(self):
        dsn = os.environ["ILFA_BOT_TEST_DSN"]
        with psycopg.connect(dsn) as db:
            dbname = db.info.dbname
            if not dbname.startswith("ilfa_test_"):
                self.fail("Clinic checks require an ilfa_test_* database")
            self.pid = db.execute("""
                INSERT INTO ilfa.patients(full_name_norm) VALUES (gen_random_uuid()::text)
                RETURNING patient_id
            """).fetchone()[0]
            self.phone = "+7" + f"{self.pid:010d}"
            self.chat = 10000 + self.pid
            db.execute("""
                INSERT INTO ilfa.patient_contacts_private(patient_id, phone, phone_verified_on, consent_pdn, consent_marketing)
                VALUES (%s, %s, CURRENT_DATE, true, true)
            """, (self.pid, self.phone))
            db.execute("""
                UPDATE ilfa.clinic_settings SET clinic_address='Тестовый адрес', clinic_phone='+70000000000',
                    booking_url='https://clinic-demo.ru/book', privacy_policy_url='https://clinic-demo.ru/privacy'
            """)
        settings = patch.dict(os.environ, {"TG_PRIVACY_MODE": "", "MESSAGING_TELEGRAM_TEST_BUILD": "false"})
        settings.start()
        self.addCleanup(settings.stop)
        self.bot = ClinicBot(RecordedTelegram(), dsn)

    def click(self, text="", **fields):
        return self.send(self.bot, text, chat_id=self.chat, **fields)

    def actives(self):
        with self.bot.connection() as db:
            return db.execute(
                "SELECT telegram_status FROM ilfa.patient_contacts_private WHERE patient_id=%s", (self.pid,)
            ).fetchone()[0]

    def attach(self):
        self.click(contact={"user_id": self.chat, "phone_number": self.phone})
        self.assertIn(self.bot.AGREE_BUTTON, buttons(self.bot.telegram.replies[-1]))
        self.click(self.bot.AGREE_BUTTON)

    def test_contact_and_booking_without_link(self):
        self.assertEqual(buttons(self.click("/start")), [BOOK, REMINDERS, PROFILE, CONTACTS, CONNECT])
        self.assertIn("Тестовый адрес", self.click(CONTACTS)["text"])
        self.assertIn("inline_keyboard", self.click(BOOK)["reply_markup"])
        with self.bot.connection() as db:
            db.execute("UPDATE ilfa.clinic_settings SET booking_url='https://example.invalid/booking'")
        reply = self.click(BOOK)
        self.assertIn("+70000000000", reply["text"])
        self.assertNotIn("inline_keyboard", reply["reply_markup"])

    def test_link_private_content_and_opt_out(self):
        self.assertIn(CONNECT, buttons(self.click(PROFILE)))
        self.assertEqual(self.click(CONNECT)["reply_markup"]["keyboard"][0][0],
                         {"text": SHARE_CONTACT, "request_contact": True})
        self.click(contact={"user_id": self.chat + 1, "phone_number": self.phone})
        self.assertNotIn(self.bot.AGREE_BUTTON, buttons(self.bot.telegram.replies[-1]))
        self.attach()
        self.assertEqual(self.actives(), "ACTIVE")
        profile = self.click(PROFILE)
        self.assertEqual(profile["chat_id"], self.chat)
        self.assertTrue(profile["protect_content"])
        self.assertIn(f"Номер карточки: {self.pid}", profile["text"])
        self.assertIn("Дата рождения: Не указана", profile["text"])
        self.assertIn("Последний визит: Пока нет записей", profile["text"])
        self.assertIn(VISITS, buttons(profile))
        self.assertNotIn(NEXT_STEP, buttons(profile))
        self.assertIn("пока нет", self.click(REMINDERS)["text"])
        with self.bot.connection() as db:
            visit_id = db.execute("""
                INSERT INTO ilfa.visits (source_filename, source_sha256, patient_id, visit_date)
                VALUES (%s, %s, %s, '2026-09-18') RETURNING visit_id
            """, (str(self.pid), str(self.pid), self.pid)).fetchone()[0]
            db.execute("""
                INSERT INTO ilfa.services_rendered (visit_id, patient_id, visit_date, source_row,
                                                    raw_service_name, service_category)
                VALUES (%s, %s, '2026-09-18', 1, 'Профгигиена', 'Гигиена')
            """, (visit_id, self.pid))
            db.execute("""
                INSERT INTO ilfa.visits (source_filename, source_sha256, patient_id, visit_date, empty_reason_code)
                VALUES (%s, %s, %s, '2026-09-19', 'CANCELLED_OR_RESCHEDULED')
            """, (f"cancel-{self.pid}", f"cancel-{self.pid}", self.pid))
            db.execute("""
                INSERT INTO ilfa.patient_analytics_mart (patient_id, trigger_code, trigger_reason)
                VALUES (%s, 'HYGIENE_OVERDUE', 'После последней гигиены прошло больше полугода.')
            """, (self.pid,))
            db.execute("""
                INSERT INTO ilfa.communications_cache(patient_id, trigger_code, tone_style,
                                                       generated_text_masked, final_text, status)
                VALUES (%s, 'TEST', 'care_neutral', 'masked', 'Одобренный тестовый текст <пример> & детали', 'APPROVED'),
                       (%s, 'NEW', 'care_neutral', 'masked', 'Скрытый черновик', 'DRAFT')
            """, (self.pid, self.pid))
        reply = self.click(REMINDERS)
        self.assertIn("Одобренный тестовый текст &lt;пример&gt; &amp; детали", reply["text"])
        self.assertNotIn("Скрытый черновик", reply["text"])
        self.assertTrue(reply["protect_content"])
        history = self.click(VISITS)
        self.assertIn("18.09.2026", history["text"])
        self.assertIn("Профгигиена", history["text"])
        self.assertIn("Запись отменена или перенесена", history["text"])
        self.assertTrue(history["protect_content"])
        with self.bot.connection() as db:
            db.execute("UPDATE ilfa.patients SET full_name_norm=%s,birth_date=%s WHERE patient_id=%s",
                       ("Тестов андрей <тест>", date(1989, 5, 6), self.pid))
        profile = self.click(PROFILE)
        self.assertIn(NEXT_STEP, buttons(profile))
        self.assertIn(CONTACTS, buttons(profile))
        self.assertIn("ФИО: Тестов Андрей &lt;Тест&gt;", profile["text"])
        self.assertIn("Дата рождения: 06.05.1989", profile["text"])
        self.assertIn("Телефон: +7 ••• ••• " + self.phone[-4:-2] + " " + self.phone[-2:], profile["text"])
        self.assertNotIn(self.phone, profile["text"])
        self.assertIn("Последний визит: 18.09.2026", profile["text"])
        self.assertNotIn("ФИО:", self.send(self.bot, PROFILE, chat_id=self.chat + 999)["text"])
        count = len(self.bot.telegram.replies)
        self.bot.handle({"message": {"chat": {"type": "group", "id": self.chat}, "text": PROFILE}})
        self.assertEqual(len(self.bot.telegram.replies), count)
        step = self.click(NEXT_STEP)
        self.assertIn("Согласовать визит на профессиональную гигиену", step["text"])
        self.assertIn("больше полугода", step["text"])
        self.assertIn(BOOK, buttons(step))
        self.assertTrue(step["protect_content"])
        reply = self.send(self.bot, REMINDERS, chat_id=self.chat + 999)
        self.assertNotIn("Одобренный", reply["text"])
        with patch.dict(os.environ, {"TG_PRIVACY_MODE": "neutral"}):
            neutral_profile = self.click(PROFILE)
            self.assertNotIn(VISITS, buttons(neutral_profile))
            self.assertNotIn("ФИО:", neutral_profile["text"])
            self.assertNotIn("protect_content", neutral_profile)
            self.assertNotIn("Одобренный", self.click(REMINDERS)["text"])
            self.assertNotIn("18.09.2026", self.click(VISITS)["text"])
        with self.bot.connection() as db:
            db.execute("UPDATE ilfa.patient_contacts_private SET consent_marketing=false WHERE patient_id=%s", (self.pid,))
        self.assertIn("Общие уведомления", self.click(REMINDERS)["text"])
        self.assertNotIn(VISITS, buttons(self.click(PROFILE)))
        with patch.dict(os.environ, {"MESSAGING_TELEGRAM_TEST_BUILD": "true", "MESSAGING_DRY_RUN": "true",
                                     "APP_PUBLIC_URL": "http://localhost:3000"}):
            self.assertNotIn("ФИО:", self.click(PROFILE)["text"])
        self.assertIn(CONFIRM_STOP, buttons(self.click(TURN_OFF)))
        self.assertEqual(self.actives(), "ACTIVE")
        self.click(CONFIRM_STOP)
        self.assertEqual(self.actives(), "UNSUBSCRIBED")
        self.assertNotIn("Одобренный", self.click(REMINDERS)["text"])
        self.attach()
        self.assertEqual(self.actives(), "ACTIVE")
        self.click("/stop")
        self.assertEqual(self.actives(), "UNSUBSCRIBED")
        with self.bot.connection() as db:
            actions = db.execute("""SELECT action FROM ilfa.telegram_consent_log WHERE patient_id=%s
                                 ORDER BY created_at, action""", (self.pid,)).fetchall()
        self.assertCountEqual(actions, [("GRANTED",), ("REVOKED_BY_USER",)] * 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
