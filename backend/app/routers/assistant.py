"""Staff assistant with conversational answers and local calculation tools."""

from datetime import date
from decimal import Decimal
from math import ceil
import re
from threading import BoundedSemaphore
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..analytics.roi_calc import calculate_roi_scenario
from ..llm.generator import FALLBACK_TEMPLATES, format_reminder, gigachat_prompt, validated_reminder
from ..llm.gigachat import request_chat, request_reminder

router = APIRouter(prefix="/api/assistant", tags=["assistant"])
_generation_slots = BoundedSemaphore(2)

CLINICAL_REASONS = {
    "IMPLANT_NO_CROWN": "В истории есть установка импланта, а следующий этап постоянного протезирования не отмечен.",
    "ORTHO_CONTROL": "По истории подошёл срок контрольного визита к ортодонту.",
    "ENDO_FOLLOWUP": "После лечения каналов в истории не отмечено завершение восстановления зуба.",
    "DIAG_NO_TREATMENT": "После диагностики в истории не найден переход к лечению.",
    "HYGIENE_OVERDUE": "С последней профессиональной гигиены прошло больше 180 дней.",
    "PERIO_SUPPORT": "После пародонтологического лечения подошёл срок поддерживающего осмотра.",
    "KIDS_CHECKUP": "По истории подошёл срок планового осмотра ребёнка.",
}


class AssistantModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RoiSnapshot(AssistantModel):
    patients: int = Field(ge=0, le=10_000_000)
    audience: int = Field(ge=0, le=10_000_000)
    checks: Decimal = Field(ge=0, le=10 ** 15)
    lift: Decimal = Field(ge=0, le=100)
    margin: Decimal = Field(ge=0, le=100)
    contact: Decimal = Field(ge=0, le=1_000_000)
    fixed: Decimal = Field(ge=0, le=1_000_000_000)
    date_from: date | None = None
    date_to: date | None = None
    as_of: date | None = None
    demo: bool = False

    @model_validator(mode="after")
    def check_scope(self):
        if self.patients > self.audience or (self.date_from is None) != (self.date_to is None):
            raise ValueError("Invalid ROI scope")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("Invalid ROI period")
        return self


class DraftContext(AssistantModel):
    trigger: str | None = Field(default=None, max_length=32)
    tone: Literal["care_neutral", "care_warm", "care_parent", "care_neutral_parent"] = "care_neutral"


class AssistantTurn(AssistantModel):
    question: str = Field(min_length=1, max_length=500)
    answer: str = Field(min_length=1, max_length=2400)


class AssistantRequest(AssistantModel):
    question: str = Field(min_length=1, max_length=500)
    area: Literal["dashboard", "queue", "roi", "upload"]
    roi: RoiSnapshot | None = None
    draft: DraftContext | None = None
    history: list[AssistantTurn] = Field(default_factory=list, max_length=6)
    action: Literal["roi", "break_even", "contact_scenario", "draft", "clinical_reason"] | None = None


class AssistantReply(BaseModel):
    answer: str
    source: Literal["local", "gigachat", "template"] = "local"
    draft: str | None = None


def number(value, digits=0):
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def rub(value):
    return f"{number(value)} ₽"


def roi_reply(snapshot: RoiSnapshot | None, question: str) -> AssistantReply:
    if snapshot is None or snapshot.patients == 0:
        return AssistantReply(answer="Откройте «Экономику и ROI» и дождитесь расчёта для непустой выборки. Помощник использует параметры, которые видны на экране.")

    match = re.search(
        r"контакт[а-яё]*\s*(?:(?:стоит|будет стоить|по|до|составит|равна?)\s*)?[:=]?\s*(\d{1,7}(?:[.,]\d{1,2})?)(?![\d.,])",
        question,
    )
    contact = Decimal(match[1].replace(",", ".")) if match else snapshot.contact
    if contact > 1_000_000:
        return AssistantReply(answer="Введите стоимость контакта от 0 до 1 000 000 ₽.")

    def scenario(cost):
        return calculate_roi_scenario(
            snapshot.patients, 0, snapshot.lift, cost, snapshot.margin,
            campaign_cost_fixed=snapshot.fixed, audience_size=snapshot.audience, expected_checks=snapshot.checks,
        )

    result = scenario(contact)
    if snapshot.date_from:
        period = f"{snapshot.date_from:%d.%m.%Y} — {snapshot.date_to:%d.%m.%Y}"
    elif snapshot.as_of:
        period = f"Вся история по {snapshot.as_of:%d.%m.%Y}"
    else:
        period = "Вся доступная история"
    scope = f"{period}. Аудитория: {number(snapshot.patients)} чел."
    if snapshot.demo:
        scope += " Демоданные."
    budget = result["campaign_cost_rub"]
    roi = result["roi_pct"]
    roi_text = f"{number(roi, 1)} %" if roi is not None else "не определён при нулевом бюджете"

    if match:
        baseline = scenario(snapshot.contact)
        delta = result["net_profit_rub"] - baseline["net_profit_rub"]
        return AssistantReply(answer=(
            f"{scope}\n\nПри стоимости контакта {rub(contact)} бюджет составит {rub(budget)}, "
            f"чистый эффект — {rub(result['net_profit_rub'])}, ROI — {roi_text}.\n\n"
            f"Изменение эффекта относительно {rub(snapshot.contact)} за контакт: {rub(delta)}. "
            "Допущения в калькуляторе сохранились."
        ))
    if re.search(r"срок окупаем|за сколько.*окуп|сколько дн.*окуп", question):
        days = result["payback_days"]
        if days is None:
            return AssistantReply(answer=f"{scope}\n\nПри нулевом маржинальном доходе срок окупаемости не рассчитывается.")
        detail = "Это выходит за 90-дневный горизонт кампании." if days > 90 else "Расчёт предполагает равномерный приток маржинального дохода."
        return AssistantReply(answer=f"{scope}\n\nОценка срока окупаемости — {ceil(days)} дн. {detail}")
    if re.search(r"безубыт|окупаем", question):
        per_return = (result["avg_check_rub"] or 0) * float(snapshot.margin) / 100
        if not per_return:
            return AssistantReply(answer=f"{scope}\n\nПри нулевом маржинальном доходе на возврат точка безубыточности не рассчитывается.")
        minimum = result["break_even_patients"]
        threshold = 100 * budget / per_return / snapshot.patients
        feasibility = "При таком бюджете всей выбранной аудитории недостаточно для окупаемости." if minimum > snapshot.patients else ""
        return AssistantReply(answer=(
            f"{scope}\n\nДля покрытия бюджета {rub(budget)} нужно не меньше {number(minimum)} дополнительных платных визитов. "
            f"Порог до округления — {number(threshold, 1)} % аудитории.\n\n"
            f"Расчёт: бюджет делится на маржинальный доход с одного возврата ({rub(per_return)}). {feasibility}"
        ).rstrip())
    return AssistantReply(answer=(
        f"{scope}\n\nЭффект = маржинальный доход {rub(result['extra_margin_rub'])} − бюджет {rub(budget)}. "
        f"Получается {rub(result['net_profit_rub'])}. ROI — {roi_text}.\n\n"
        f"Допущения на 90 дней: добавочный возврат {number(snapshot.lift, 1)} %, "
        f"маржа {number(snapshot.margin, 1)} %, контакт {rub(contact)}. "
        "Это расчётный сценарий кампании."
    ))


def draft_reply(context: DraftContext | None, question: str) -> AssistantReply:
    if context is None:
        return AssistantReply(answer="Откройте карточку пациента в «Очереди и письмах», затем попросите предложить вариант напоминания.")
    tone = context.tone
    if re.search(r"нейтрал|сдержан|официал", question):
        tone = "care_neutral_parent" if "parent" in tone else "care_neutral"
    elif re.search(r"тепл|мягче|доброжел", question) and "parent" not in tone:
        tone = "care_warm"

    shorter = bool(re.search(r"короче|сократ|коротк|кратк", question))
    brief = " Сожмите основную часть до двух предложений общей длиной до 130 символов." if shorter else ""
    # Only the standard scenario and a fixed style instruction leave the application.
    if _generation_slots.acquire(blocking=False):
        try:
            result = request_reminder(gigachat_prompt(context.trigger, tone) + brief)
        finally:
            _generation_slots.release()
        if result.text and (not shorter or len(result.text) <= 150):
            if draft := validated_reminder(result.text):
                return AssistantReply(
                    answer="Вариант по текущему поводу для связи. Проверьте текст перед согласованием.",
                    source="gigachat", draft=draft,
                )
    example = FALLBACK_TEMPLATES.get(context.trigger, FALLBACK_TEMPLATES["DEFAULT"])
    if shorter:
        lead = example.split(". ", 1)[0].rstrip(".")
        example = f"{lead}. Подберём удобное время визита." if len(lead) <= 120 else example
    return AssistantReply(
        answer="Сейчас использован шаблон клиники. Проверьте текст перед согласованием.",
        source="template", draft=format_reminder(example),
    )


AREA_LABELS = {
    "dashboard": "Показатели",
    "queue": "Очередь и письма",
    "roi": "Экономика и ROI",
    "upload": "Качество данных",
}
ROI_DEFINITION = (
    "ROI расшифровывается как Return on Investment — рентабельность инвестиций. "
    "Показатель отвечает на вопрос: сколько прибыли принес каждый вложенный рубль.\n\n"
    "Формула: (доход от вложения − затраты) / затраты × 100 %. "
    "Например, при затратах 100 ₽ и доходе 130 ₽ ROI равен 30 %. "
    "В «Ильфе» для напоминаний берётся маржинальный доход кампании."
)
DEFINITION_REQUEST = re.compile(
    r"(?=.*(?:\broi\b|\bрои\b))(?=.*(?:что такое|расшифр|что означает|что значит|что это))"
)
SCREEN_ROI_REQUEST = re.compile(
    r"(?:текущ|на экране|в моей выборке|по этой выборке|для нашей кампании).{0,30}(?:\broi\b|\bрои\b)"
    r"|(?:\broi\b|\bрои\b).{0,30}(?:на экране|в моей выборке|по этой выборке|для нашей кампании)"
)
CONTACT_PRICE_REQUEST = re.compile(r"контакт\w*\s*(?:(?:стоит|будет стоить|по|до|составит|равна?)\s*)?[:=]?\s*\d")
DRAFT_REQUEST = re.compile(
    r"(?=.*(?:черновик|напоминани|письм))(?=.*(?:предлож|сдела|напиш|перепиш|сформулир|сократ|подготов))"
)
IDENTIFIERS = re.compile(
    r"\b[\w.%+-]+@[\w.-]+\.[a-zа-я]{2,}\b"
    r"|(?<!\w)\+?[ \t(]*\d(?:[ \t\u00a0()-]*\d){9,14}(?!\w)"
    r"|\b(?:фио|дата рождения|номер карты|паспорт|снилс|полис|пароль|api[_ -]?key|токен доступа)\s*[:=]"
    r"|\b(?:пациент|пациента|карточка|карты)\s*[№#]\s*\d+"
    r"|\b(?:медкарта|карточка пациента|история болезни)\s*[:=]",
    re.IGNORECASE,
)
PATIENT_NAME = re.compile(
    r"\b[А-ЯЁ][а-яё-]{2,}(?:ов|ев|ин|ова|ева|ина|енко|ский|ская)\s+[А-ЯЁ][а-яё-]{2,}\b"
    r"|\b[А-ЯЁ][а-яё-]{2,}\s+[А-ЯЁ][а-яё-]{2,}(?:ов|ев|ин|ова|ева|ина|енко|ский|ская)\b"
    r"|(?:\b[А-ЯЁ][а-яё-]+\s+){2}[А-ЯЁ][а-яё-]+(?:вич|вна)\b"
)
PRIVACY_REPLY = "Уберите личные данные из вопроса и повторите его. Например, замените имя на «пациент», а номер и контакты оставьте в его карточке."

SYSTEM_PROMPT = """Ты — чат-помощник ILFA, локальной платформы для анализа визитов, прогноза и подготовки напоминаний клиники.
Отвечай на языке пользователя. Сначала ответь на последний вопрос, затем добавляй пример или пояснение, если оно полезно.
На общий вопрос о термине дай определение, простую формулу или небольшой учебный пример. ROI означает Return on Investment.
Подставляй цифры рабочего экрана только по просьбе о текущих данных. Отделяй пример и сценарные допущения от фактических цифр.
Если для ответа не хватает данных, скажи каких. Не утверждай, что видел карточки, отправил сообщение или выполнил действие.
Можешь помогать с обычными рабочими вопросами, текстами, идеями и уточнениями. Не делай медицинских выводов о конкретном пациенте.
В ILFA месячные показатели и прогнозный срез различаются. Ошибки разбора видны по партиям в «Качестве данных».
Черновик можно вставить в редактор после просмотра. Администратор проверяет текст, выбирает действие и сам его подтверждает.
Для ответа используй обычный текст, короткие абзацы и списки по необходимости. Не завершай ответ общим рекламным призывом."""


def contains_identifiers(text: str) -> bool:
    return bool(IDENTIFIERS.search(text) or PATIENT_NAME.search(text))


def general_reply(request: AssistantRequest, question: str) -> AssistantReply:
    definition = bool(DEFINITION_REQUEST.search(question))
    system = f"{SYSTEM_PROMPT}\nТекущий раздел: {AREA_LABELS[request.area]}."
    if definition:
        system += "\nПользователь спрашивает определение. Если даёшь пример, возьми круглые вымышленные суммы вместо цифр из диалога."
    elif request.roi and request.roi.patients:
        system += (
            "\nПодтверждённый снимок калькулятора, используй только по запросу о текущих цифрах:"
            f"\n{roi_reply(request.roi, '').answer}"
        )
    messages = [{"role": "system", "content": system}]
    for turn in request.history:
        if not (contains_identifiers(turn.question) or contains_identifiers(turn.answer)):
            messages.extend((
                {"role": "user", "content": turn.question},
                {"role": "assistant", "content": turn.answer},
            ))
    messages.append({"role": "user", "content": request.question})
    if not _generation_slots.acquire(blocking=False):
        reason = "busy"
    else:
        try:
            result = request_chat(messages)
        finally:
            _generation_slots.release()
        if result.text:
            return AssistantReply(answer=result.text[:2400], source="gigachat")
        reason = result.reason
    if definition:
        return AssistantReply(answer=ROI_DEFINITION)
    if reason == "busy":
        return AssistantReply(answer="Сейчас помощник занят. Повторите вопрос через несколько секунд.")
    return AssistantReply(answer="GigaChat сейчас недоступен. Повторите вопрос чуть позже. Расчёт ROI и сценарии стоимости контакта доступны по кнопкам в чате.")


@router.post("/chat", response_model=AssistantReply)
def ask(request: AssistantRequest):
    question = request.question.casefold().replace("ё", "е")
    if request.action in ("roi", "break_even", "contact_scenario"):
        if request.action == "break_even":
            question = "точка безубыточности"
        return roi_reply(request.roi, question)
    if request.action == "clinical_reason":
        reason = CLINICAL_REASONS.get(request.draft.trigger) if request.draft else None
        return AssistantReply(answer=(f"{reason}\n\nПовод определяется по истории визитов. Перед связью с пациентом проверьте карточку." if reason
                                      else "Для открытой карточки клинический повод не указан. Посмотрите историю визитов в очереди."))
    if request.action == "draft" or (request.area == "queue" and DRAFT_REQUEST.search(question)):
        return draft_reply(request.draft, question)
    if contains_identifiers(request.question):
        return AssistantReply(answer=PRIVACY_REPLY)
    if request.roi and request.history and CONTACT_PRICE_REQUEST.search(request.history[-1].question.casefold()):
        followup = re.fullmatch(r"(?:а\s+)?(?:если\s+)?(?:при\s+|по\s+)?(\d{1,7}(?:[.,]\d{1,2})?)\s*(?:₽|рубл\w*)?\s*[?]?", question)
        if followup:
            return roi_reply(request.roi, f"контакт {followup[1]}")
    if not DEFINITION_REQUEST.search(question) and (
        SCREEN_ROI_REQUEST.search(question)
        or (request.area == "roi" and CONTACT_PRICE_REQUEST.search(question))
        or (request.roi and re.search(r"как получилась точка безубыточности", question))
    ):
        return roi_reply(request.roi, question)
    return general_reply(request, question)
