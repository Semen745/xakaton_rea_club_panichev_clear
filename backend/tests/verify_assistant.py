"""Assistant scenarios using synthetic UI snapshots and a fake GigaChat."""
from unittest import TestCase
from unittest.mock import patch

from pydantic import ValidationError

from backend.app.llm.gigachat import Completion
from backend.app.routers.assistant import AssistantRequest, ask


SNAPSHOT = {
    "patients": 100, "audience": 100, "checks": 1_000_000, "lift": 12, "margin": 42,
    "contact": 65, "fixed": 25_000, "date_from": "2026-09-01", "date_to": "2026-09-30",
}


class AssistantChecks(TestCase):
    def test_roi_uses_snapshot_and_cost_scenario_without_mutating_it(self):
        request = AssistantRequest(area="roi", question="Объясни текущий ROI", roi=SNAPSHOT)
        result = ask(request)
        self.assertIn("01.09.2026", result.answer)
        self.assertIn("18 900 ₽", result.answer)
        scenario = ask(request.model_copy(update={"question": "Что изменится при стоимости контакта 80 ₽?"}))
        self.assertIn("17 400 ₽", scenario.answer)
        self.assertIn("-1 500 ₽", scenario.answer)
        self.assertEqual(request.roi.contact, 65)
        threshold = ask(request.model_copy(update={"question": "Как получилась точка безубыточности?"}))
        self.assertIn("8 дополнительных платных визитов", threshold.answer)
        followup = ask(AssistantRequest(area="roi", question="А при 100 ₽?", roi=SNAPSHOT,
                                        history=[{"question": "Что изменится при стоимости контакта 80 ₽?",
                                                  "answer": scenario.answer}]))
        self.assertIn("15 400 ₽", followup.answer)

    def test_bad_snapshot_and_private_fields_do_not_pass_validation(self):
        with self.assertRaises(ValidationError):
            AssistantRequest(area="roi", question="ROI", roi={**SNAPSHOT, "audience": 1})
        with self.assertRaises(ValidationError):
            AssistantRequest(area="queue", question="Черновик", draft={"patient_id": 1919})

    def test_draft_never_sends_free_text_or_arbitrary_context_to_provider(self):
        with patch("backend.app.routers.assistant.request_reminder", return_value=Completion(
            "Напоминаем о плановом осмотре. Поможем согласовать время."
        )) as provider:
            reply = ask(AssistantRequest(area="queue", question="Перепиши напоминание для Иванова +79990000001",
                                         draft={"trigger": "Private marker 123", "tone": "care_neutral"}))
        prompt = provider.call_args.args[0]
        self.assertNotIn("Иванова", prompt)
        self.assertNotIn("79990000001", prompt)
        self.assertNotIn("Private marker", prompt)
        self.assertEqual(reply.source, "gigachat")
        self.assertIn("[ИМЯ]", reply.draft)

    def test_rejected_output_falls_back_to_short_template(self):
        with patch("backend.app.routers.assistant.request_reminder", return_value=Completion("Акция: http://example.invalid")):
            reply = ask(AssistantRequest(area="queue", question="Предложи короткое напоминание",
                                         draft={"trigger": "HYGIENE_OVERDUE"}))
        self.assertEqual(reply.source, "template")
        self.assertIn("профессиональной гигиены", reply.draft)
        self.assertNotIn("http", reply.draft)

    def test_roi_definition_uses_chat_without_current_numbers(self):
        question = "А что такое ROI вообще и как оно расшифровывается?"
        with patch("backend.app.routers.assistant.request_chat", return_value=Completion(
            "ROI — Return on Investment, рентабельность инвестиций."
        )) as chat:
            reply = ask(AssistantRequest(area="roi", question=question, roi=SNAPSHOT))
        payload = chat.call_args.args[0]
        self.assertEqual(payload[-1], {"role": "user", "content": question})
        self.assertNotIn("31 500", payload[0]["content"])
        self.assertNotIn("01.09.2026", payload[0]["content"])
        self.assertIn("Return on Investment", reply.answer)

    def test_general_chat_preserves_safe_history_and_skips_identifiers(self):
        history = [
            {"question": "Для чего нужны KPI?", "answer": "Это ключевые показатели результатов."},
            {"question": "Позвони +7 (999) 000-00-01", "answer": "Уберите личные данные."},
        ]
        with patch("backend.app.routers.assistant.request_chat", return_value=Completion("Например, конверсия.")) as chat:
            result = ask(AssistantRequest(area="dashboard", question="А можешь привести пример?", history=history))
        messages = chat.call_args.args[0]
        self.assertEqual([entry["role"] for entry in messages], ["system", "user", "assistant", "user"])
        self.assertNotIn("999", str(messages))
        self.assertEqual(result.source, "gigachat")

    def test_contact_and_name_are_blocked_before_provider(self):
        with patch("backend.app.routers.assistant.request_chat") as chat:
            for question in ("Что обсудить с Иванов Иван?", "Где проверить +7 999 000 00 01?",
                             "Напиши на user@example.com"):
                answer = ask(AssistantRequest(area="dashboard", question=question))
                self.assertIn("Уберите личные данные", answer.answer)
        chat.assert_not_called()
