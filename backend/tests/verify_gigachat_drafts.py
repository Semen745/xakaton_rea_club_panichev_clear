"""Regression checks for GigaChat prompts, fallbacks and the draft editor."""
import os
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from uuid import uuid4

from backend.app.llm import generator, gigachat
from backend.app.messaging.renderer import DEFAULT_BOOKING_URL, append_clinic_cta, with_booking
from backend.app.routers.messages import MessagePatch


class ReminderTests(TestCase):
    def test_request_errors_have_safe_codes(self):
        for error, expected in (
            (HTTPError(gigachat.OAUTH_URL, 401, "SECRET", {}, None), "authorization"),
            (FileNotFoundError("SECRET"), "certificate"),
            (URLError(TimeoutError("SECRET")), "timeout"),
            (HTTPError(gigachat.CHAT_URL, 503, "SECRET", {}, None), "provider_http"),
            (URLError(ConnectionRefusedError("SECRET")), "connection"),
        ):
            with self.subTest(reason=expected), patch.dict(os.environ, {"GIGACHAT_AUTH_KEY": "test"}), \
                patch.object(gigachat, "_access_token", side_effect=error):
                with self.assertLogs(gigachat.LOGGER, level="WARNING") as logs:
                    self.assertEqual(gigachat.request_reminder("Synthetic test").reason, expected)
                self.assertNotIn("SECRET", "\n".join(logs.output))
        with patch.dict(os.environ, {"GIGACHAT_AUTH_KEY": ""}):
            self.assertEqual(gigachat.request_reminder("Synthetic test").reason, "missing_key")

    def test_tone_service_greeting_and_no_private_prompt_fields(self):
        done = gigachat.Completion("Добрый день, ВымышленноеИмя! Напоминаем о визите.")
        with patch.object(generator, "request_reminder", return_value=done) as call, patch.object(generator, "event"):
            body, provider, reason = generator.generate_masked_draft(
                None, None, "ORTHO_CONTROL", "care_warm", "Плановый контрольный осмотр и активация у ортодонта",
                [{"label_ru": "PRIVATE_RISK"}],
            )
            self.assertEqual((provider, reason), ("gigachat", None))
            self.assertEqual(body, with_booking(generator.format_reminder("Напоминаем о визите.")))
            prompt = call.call_args.args[0]
            self.assertIn("доброжелательно и сдержанно", prompt)
            self.assertIn("плановый осмотр у ортодонта", prompt)
            self.assertNotIn("PRIVATE_RISK", prompt)
            generator.generate_masked_draft(None, None, "ORTHO_CONTROL", "RAW_TONE", "PRIVATE_SERVICE")
            prompt = call.call_args.args[0]
            self.assertNotIn("RAW_TONE", prompt)
            self.assertNotIn("PRIVATE_SERVICE", prompt)

    def test_fallback_reason_and_percent(self):
        with patch.object(generator, "request_reminder", return_value=gigachat.Completion("Скидка 20%")), \
            patch.object(generator, "event") as events:
            self.assertEqual(generator.generate_masked_draft(None, None, "DEFAULT")[1:], ("template", "validation"))
            self.assertEqual(events.call_args_list[0].args[3], "gigachat_fallback_validation")
        with patch.object(generator, "request_reminder") as call, patch.object(generator, "event"):
            self.assertEqual(
                generator.generate_masked_draft(None, None, "DEFAULT", use_gigachat=False)[1:],
                ("template", "scheduled_template"),
            )
            call.assert_not_called()
        self.assertFalse(generator.has_stop_words("100%"))
        self.assertTrue(generator.has_stop_words("скидка 20%"))

    def test_legacy_drafts_reserve_space_for_the_booking_link(self):
        body = "А" * 590
        legacy = body + "\nОнлайн-запись клиники: https://example.invalid/" + "a" * 180
        cur = Mock()
        cur.execute.return_value.fetchone.side_effect = [
            (None, "U", None, 1, "DEFAULT", "care_neutral", None, None),
            (DEFAULT_BOOKING_URL,),
            (1, body, legacy, "template", "DRAFT", "care_neutral", None, "scheduled_template"),
        ]
        with patch.object(generator, "event"):
            draft = generator.ensure_patient_draft(cur, 1)
        self.assertTrue(draft["body_text"].endswith(DEFAULT_BOOKING_URL))
        self.assertLessEqual(len(draft["body_text"]), 600)
        self.assertEqual(MessagePatch(body_text=draft["body_text"]).body_text, draft["body_text"])
        delivery = {"tracking_uuid": uuid4(), "unsubscribe_token": uuid4()}
        links = {"booking_url": "https://example.invalid/new", "telegram_channel_url": "https://t.me/example"}
        rendered = append_clinic_cta(legacy, links, delivery)
        self.assertTrue(rendered["body"].endswith(links["booking_url"]))
        self.assertLessEqual(len(rendered["body"]), 600)
        self.assertEqual(len(rendered["buttons"]), 3)
        self.assertNotIn("a" * 180, rendered["html"])

    def test_prefill_only_counts_new_drafts_towards_gigachat_limit(self):
        cur = Mock()
        cur.execute.return_value.fetchall.return_value = [(1,), (2,), (3,), (4,)]
        outcomes = [{"from_cache": hit} for hit in (True, False, False, False)]
        with patch.dict(os.environ, {"GIGACHAT_PREFILL_LIMIT": "2"}), \
            patch.object(generator, "ensure_patient_draft", side_effect=outcomes) as generate:
            self.assertEqual(generator.prefill_top_drafts(cur, None), 3)
            self.assertEqual([call.kwargs["use_gigachat"] for call in generate.call_args_list], [True, True, True, False])
