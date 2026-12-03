"""Caring patient communication generator (152-FZ safe, 7 fallback templates, DRAFT->APPROVED->SENT)."""
import json
import logging
import os
import re
import time
from urllib import request as urllib_request
from urllib.parse import urlsplit

from ..db import ADVISORY_LOCK_DRAFT
from ..logger import event
from ..messaging.renderer import booking_url, DEFAULT_BOOKING_URL, MAX_REMINDER, strip_booking, with_booking
from .gigachat import request_reminder

STOP_WORDS = re.compile(
    r"скидк\w*|акци[яиюей]|распродаж\w*|успей\w*|только\s+сегодня|горящ\w*|срочно\s+запиш|промокод",
    re.IGNORECASE,
)

# Seven verified caring templates (one per clinical trigger from docs/triggers.md).
# Strictly gender-neutral so they work cleanly for gender='U' (28% of base) as well as M/F.
FALLBACK_TEMPLATES = {
    "IMPLANT_NO_CROWN": (
        "Напоминаем о контрольном осмотре после имплантации. "
        "Пожалуйста, свяжитесь с администратором клиники, чтобы выбрать удобное время визита."
    ),
    "ORTHO_CONTROL": (
        "Напоминаем о плановом осмотре у ортодонта. "
        "Пожалуйста, свяжитесь с администратором клиники, чтобы согласовать дату и время приёма."
    ),
    "ENDO_FOLLOWUP": (
        "Напоминаем о контрольном осмотре после лечения корневых каналов. "
        "Если Вы готовы запланировать визит, администратор клиники поможет подобрать удобное время."
    ),
    "DIAG_NO_TREATMENT": (
        "Если Вы хотели бы обсудить результаты диагностики или уточнить план лечения, "
        "пожалуйста, свяжитесь с администратором клиники. Мы поможем согласовать время консультации."
    ),
    "HYGIENE_OVERDUE": (
        "Напоминаем о плановом визите для профессиональной гигиены полости рта. "
        "Если Вы хотели бы записаться, администратор клиники поможет подобрать удобное время."
    ),
    "PERIO_SUPPORT": (
        "Напоминаем о плановом контрольном осмотре после пародонтологического лечения. "
        "Пожалуйста, свяжитесь с администратором клиники, чтобы выбрать удобное время визита."
    ),
    "KIDS_CHECKUP": (
        "Напоминаем о плановом профилактическом осмотре ребёнка. "
        "Пожалуйста, свяжитесь с администратором клиники, чтобы согласовать удобное для Вас время."
    ),
    "DEFAULT": (
        "Если Вы хотели бы запланировать профилактический осмотр или уточнить сведения о следующем визите, "
        "пожалуйста, свяжитесь с администратором клиники. Мы поможем подобрать удобное время приёма."
    ),
}
GIGACHAT_TONES = {
    "care_neutral": "Официально и нейтрально.",
    "care_warm": "Официально, доброжелательно и сдержанно.",
    "care_parent": "Официально и доброжелательно для родителя или законного представителя.",
    "care_neutral_parent": "Официально и нейтрально для родителя или законного представителя.",
}
GIGACHAT_SERVICES = {
    "Первичная диагностика и осмотр": "первичный осмотр",
    "Контроль остеоинтеграции и планирование коронки": "плановый контрольный осмотр после имплантации",
    "Плановый контрольный осмотр и активация у ортодонта": "плановый осмотр у ортодонта",
    "Осмотр после лечения каналов и планирование реставрации/коронки": "контрольный осмотр после лечения каналов",
    "Обсуждение плана лечения и удобного графика визитов": "консультация по плану лечения",
    "Плановая профессиональная гигиена полости рта": "плановый визит для профессиональной гигиены",
    "Поддерживающий пародонтологический осмотр": "плановый контрольный осмотр у пародонтолога",
    "Профилактический детский осмотр и контроль прикуса": "плановый профилактический осмотр ребёнка",
}
LEADING_GREETING = re.compile(
    r"^(?:здравствуйте|добрый день|доброе утро|добрый вечер)"
    r"(?:[ \t]*,[ \t]*[^\r\n!.?]{1,80})?[ \t]*(?:[!.]|\n|$)\s*",
    re.IGNORECASE,
)
GREETING = "Здравствуйте, [ИМЯ]!"
SIGNATURE = "С уважением,\nадминистрация клиники «Ильфа»"
FORMAL_STYLE = (
    "Напишите только основную часть короткого письма-напоминания от стоматологической клиники «Ильфа» "
    "на русском языке, в вежливом официальном тоне. Используйте 2 коротких предложения (в конце письма резервируется место для ссылки), обращение на «Вы» и гендерно-нейтральные формулировки. "
    "Спокойно укажите повод и предложите согласовать удобное время с администратором. "
    "Избегайте фамильярности, разговорных оборотов, давления, эмодзи и рекламных обещаний. "
    "Не добавляйте приветствие, имя, подпись, тему, ссылки, контакты, скидки, диагнозы или новые медицинские утверждения."
)


def format_reminder(body: str) -> str:
    return f"{GREETING}\n\n{body}\n\n{SIGNATURE}"


def validated_reminder(body: str | None, url=DEFAULT_BOOKING_URL) -> str | None:
    if not body:
        return None
    for link in {url, DEFAULT_BOOKING_URL}:
        body = re.sub(r"(?m)^[ \t]*Записаться онлайн:[ \t]*" + re.escape(link) + r"[ \t]*$", "", body)
        body = body.replace(link, "")
    body = LEADING_GREETING.sub("", body.strip(), count=1)
    if (
        not body
        or "[ИМЯ]" in body
        or has_stop_words(body)
        or re.search(r"https?://|www\.|@|^\s*(?:здравствуйте|добрый день|уважаем|с уважением)", body, re.IGNORECASE | re.MULTILINE)
    ):
        return None
    reminder = format_reminder(body)
    return reminder if len(reminder) <= 450 and len(with_booking(reminder, url)) <= MAX_REMINDER else None


def has_stop_words(text: str) -> bool:
    return bool(STOP_WORDS.search(text or ""))


def render_local_name(masked_text: str, first_name: str | None) -> str:
    """Substitute [ИМЯ] strictly inside the clinic's local contour."""
    clean_name = (first_name or "").strip()
    if clean_name:
        return masked_text.replace("[ИМЯ]", clean_name)
    # Clean greeting when first_name is unavailable
    text = re.sub(r",\s*\[ИМЯ\]", "", masked_text)
    return text.replace("[ИМЯ]", "").replace("  ", " ").strip()


class NoLLMRedirect(urllib_request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def local_llm_url(value: str) -> bool:
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        return (url.scheme in ("http", "https") and not url.username and not url.password
                and (host in ("127.0.0.1", "::1", "localhost")
                     or bool(re.fullmatch(r"[a-z][a-z0-9-]*", host))))
    except ValueError:
        return False


def _call_openai_compatible_llm(
    trigger_code: str,
    tone_style: str,
    next_best_service: str | None,
    shap_labels: list[str],
) -> str | None:
    """Send strictly depersonalized context (NO PII, [ИМЯ] placeholder only) to configured LLM."""
    url = os.getenv("LLM_BASE_URL", "").rstrip("/")
    if not url:
        return None
    external_allowed = os.getenv("LLM_ALLOW_EXTERNAL_OPENAI", "false").strip().lower() == "true"
    if not external_allowed and not local_llm_url(url):
        logging.getLogger(__name__).warning("OpenAI-compatible endpoint blocked by local-only configuration.")
        return None
    model = os.getenv("LLM_MODEL", "qwen2.5:7b-instruct")
    api_key = os.getenv("LLM_API_KEY", "")

    neutral_note = "Используй строго гендерно-нейтральные формулировки (без «вы пришли/пришла»)." if "neutral" in (tone_style or "") else ""
    prompt = (
        f"{FORMAL_STYLE} "
        f"{neutral_note} "
        f"Повод: {trigger_code}. Рекомендованный шаг: {next_best_service or 'профилактический осмотр'}. "
        f"Контекст: {'; '.join(shap_labels[:2]) if shap_labels else 'плановая забота о здоровье'}."
    )
    payload = {
        "model": model,
        "temperature": 0.4,
        "max_tokens": 220,
        "messages": [
            {"role": "system", "content": "Вы пишете официальные напоминания от имени администрации клиники «Ильфа»."},
            {"role": "user", "content": prompt},
        ],
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        req = urllib_request.Request(
            f"{url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        open_request = urllib_request.urlopen if external_allowed else urllib_request.build_opener(
            urllib_request.ProxyHandler({}), NoLLMRedirect()
        ).open
        with open_request(req, timeout=12) as resp:
            data = json.loads(resp.read(65536).decode("utf-8"))
        return validated_reminder(data["choices"][0]["message"]["content"])
    except Exception:
        return None


def gigachat_prompt(trigger_code, tone_style, next_best_service=None):
    example = FALLBACK_TEMPLATES.get(trigger_code, FALLBACK_TEMPLATES["DEFAULT"])
    tone = GIGACHAT_TONES.get(tone_style, GIGACHAT_TONES["care_neutral"])
    service = GIGACHAT_SERVICES.get(next_best_service or "", "согласование следующего визита")
    return (f"{FORMAL_STYLE} Тон письма: {tone} Рекомендованный шаг: {service}. "
            f"Пример формулировки для этого повода: {example}")


def generate_masked_draft(
    cur,
    batch_id,
    trigger_code: str,
    tone_style: str = "care_neutral",
    next_best_service: str | None = None,
    shap_reasons: list | None = None,
    use_gigachat: bool = True,
    url: str = DEFAULT_BOOKING_URL,
) -> tuple[str, str, str | None]:
    started = time.monotonic()
    reason = "scheduled_template"
    if use_gigachat:
        # GigaChat sees only the approved scenario, tone and service wording.
        result = request_reminder(gigachat_prompt(trigger_code, tone_style, next_best_service))
        draft = validated_reminder(result.text, url)
        elapsed = int((time.monotonic() - started) * 1000)
        if draft:
            event(cur, "llm", batch_id, "gigachat", elapsed)
            return with_booking(draft, url), "gigachat", None
        reason = result.reason or "validation"
        event(cur, "llm", batch_id, f"gigachat_fallback_{reason}", elapsed)
    shap_labels = [
        r.get("label_ru", "") for r in (shap_reasons or []) if isinstance(r, dict) and r.get("label_ru")
    ]
    llm_text = _call_openai_compatible_llm(trigger_code, tone_style, next_best_service, shap_labels)
    elapsed = int((time.monotonic() - started) * 1000)
    if llm_text:
        event(cur, "llm", batch_id, "local_model", elapsed)
        return with_booking(llm_text, url, truncate=True), "llm", reason if use_gigachat else None

    if os.getenv("LLM_BASE_URL", "").strip():
        event(cur, "llm", batch_id, "filter", elapsed)
    template = FALLBACK_TEMPLATES.get(trigger_code, FALLBACK_TEMPLATES["DEFAULT"])
    event(cur, "llm", batch_id, "template" if use_gigachat else "template_prefill", elapsed)
    return with_booking(format_reminder(template), url, truncate=True), "template", reason


def ensure_patient_draft(
    cur,
    patient_id: int,
    tone_override: str | None = None,
    force: bool = False,
    batch_id=None,
    use_gigachat: bool = True,
    manual: bool = False,
    source_message_id: int | None = None,
) -> dict | None:
    row = cur.execute(
        """SELECT p.first_name, p.gender, p.last_visit_date,
                  COALESCE((SELECT MAX(v.visit_id) FROM visits v WHERE v.patient_id = p.patient_id), 0) AS visit_ver,
                  COALESCE(m.trigger_code, 'DEFAULT') AS trigger_code,
                  COALESCE(m.recommended_tone, 'care_neutral') AS rec_tone,
                  m.next_best_service, m.top_shap_reasons
        FROM patients p
        LEFT JOIN patient_analytics_mart m USING (patient_id)
        WHERE p.patient_id = %s""",
        (patient_id,),
    ).fetchone()
    if not row:
        return None

    first_name, _gender, last_dt, visit_ver, trigger_code, rec_tone, next_srv, shap_reasons = row
    tone = tone_override if tone_override in GIGACHAT_TONES else rec_tone
    if _gender == "U" and tone_override not in GIGACHAT_TONES:
        tone = "care_neutral_parent" if "parent" in tone else "care_neutral"

    url = booking_url(cur)
    # Serialize writers for the same patient, including creation of the first draft.
    cur.execute("SELECT pg_advisory_xact_lock(%s, hashint8(%s::bigint))", (ADVISORY_LOCK_DRAFT, patient_id))
    source = None
    if source_message_id is not None:
        source = cur.execute(
            """SELECT generated_text_masked, final_text, llm_provider, llm_reason
               FROM communications_cache WHERE msg_id=%s AND patient_id=%s""",
            (source_message_id, patient_id),
        ).fetchone()
        if not source:
            return None

    cache_sql = """SELECT msg_id, generated_text_masked, final_text, llm_provider, status,
                          tone_style, updated_at, llm_reason, revision
                   FROM communications_cache
                   WHERE patient_id = %s AND trigger_code = %s AND tone_style = %s
                     AND COALESCE(last_visit_date, DATE '1900-01-01') = COALESCE(%s, DATE '1900-01-01')
                     AND visit_version = %s
                   ORDER BY revision DESC LIMIT 1"""
    cached = cur.execute(
        cache_sql + (" FOR UPDATE" if force or manual else ""),
        (patient_id, trigger_code, tone, last_dt, visit_ver),
    ).fetchone()
    if cached and ((not manual and not force) or (manual and cached[4] == "DRAFT")):
        event(cur, "llm", batch_id, "cache_hit")
        body = with_booking(cached[2] or render_local_name(cached[1], first_name), url, truncate=True)
        return {
            "message_id": cached[0],
            "body_text": body,
            "from_cache": True,
            "tone_style": cached[5],
            "llm_provider": cached[3],
            "llm_reason": cached[7],
            "status": cached[4],
            "updated_at": cached[6],
        }

    revision = cached[8] if cached else 0
    if cached and (manual or cached[4] == "SENT" or cur.execute(
        "SELECT 1 FROM communication_deliveries WHERE msg_id=%s LIMIT 1", (cached[0],),
    ).fetchone()):
        # A delivery belongs to the text it was created for, even after a failure.
        revision += 1

    if source:
        masked, original_body, provider, reason = source
    elif manual:
        masked = format_reminder(FALLBACK_TEMPLATES.get(trigger_code, FALLBACK_TEMPLATES["DEFAULT"]))
        original_body, provider, reason = None, "template", None
    else:
        masked, provider, reason = generate_masked_draft(
            cur, batch_id, trigger_code, tone, next_srv, shap_reasons, use_gigachat=use_gigachat, url=url
        )
        original_body = None
    body = original_body or render_local_name(masked, first_name)
    if len(body) > MAX_REMINDER:
        body = render_local_name(masked, None)
    body = with_booking(body, url, truncate=True)
    res = cur.execute(
        """INSERT INTO communications_cache (
            patient_id, trigger_code, tone_style, last_visit_date, visit_version, revision,
            generated_text_masked, final_text, llm_provider, llm_reason, status, updated_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'DRAFT', now())
        ON CONFLICT (patient_id, trigger_code, tone_style, COALESCE(last_visit_date, DATE '1900-01-01'), visit_version, revision)
        DO UPDATE SET
            generated_text_masked = EXCLUDED.generated_text_masked,
            final_text = EXCLUDED.final_text,
            llm_provider = EXCLUDED.llm_provider,
            llm_reason = EXCLUDED.llm_reason,
            status = 'DRAFT',
            updated_at = now()
        RETURNING msg_id, status, updated_at""",
        (patient_id, trigger_code, tone, last_dt, visit_ver, revision, masked, body, provider, reason),
    ).fetchone()
    return {
        "message_id": res[0],
        "body_text": body,
        "from_cache": False,
        "tone_style": tone,
        "llm_provider": provider,
        "llm_reason": reason,
        "status": res[1],
        "updated_at": res[2],
    }


def prefill_top_drafts(cur, batch_id, limit: int | None = None) -> int:
    top_n = limit or int(os.getenv("DRAFT_TOP_N", "30"))
    pids = [
        r[0]
        for r in cur.execute(
            """SELECT patient_id FROM patient_analytics_mart
            WHERE trigger_code IS NOT NULL
            ORDER BY priority_score DESC NULLS LAST, patient_id
            LIMIT %s""",
            (top_n,),
        ).fetchall()
    ]
    try:
        gigachat_slots = max(0, min(5, int(os.getenv("GIGACHAT_PREFILL_LIMIT", "0"))))
    except ValueError:
        gigachat_slots = 0
    created = 0
    for pid in pids:
        out = ensure_patient_draft(cur, pid, batch_id=batch_id, use_gigachat=gigachat_slots > 0)
        if out and not out["from_cache"]:
            created += 1
            if gigachat_slots:
                gigachat_slots -= 1
    return created


def moderate_message(cur, msg_id: int, new_status: str | None = None, body_text: str | None = None) -> dict | None:
    """Enforce strict Human-in-the-loop workflow: DRAFT -> APPROVED -> SENT."""
    row = cur.execute(
        """SELECT c.msg_id, c.status, c.final_text, c.generated_text_masked, p.first_name, p.is_demo
        FROM communications_cache c
        JOIN patients p USING (patient_id)
        WHERE c.msg_id = %s FOR UPDATE OF c""",
        (msg_id,),
    ).fetchone()
    if not row:
        return None
    _id, cur_status, cur_final, cur_masked, first_name, is_demo = row

    url = booking_url(cur)
    updated_text = with_booking(cur_final or render_local_name(cur_masked, first_name), url, truncate=True)
    if body_text is not None:
        if cur_status != "DRAFT":
            raise ValueError("ONLY_DRAFT_CAN_BE_EDITED")
        cleaned = strip_booking(body_text, url)
        if not cleaned or len(cleaned) > 600:
            raise ValueError("INVALID_TEXT_LENGTH")
        if has_stop_words(cleaned):
            raise ValueError("STOP_WORDS_DETECTED")
        updated_text = with_booking(render_local_name(cleaned, first_name), url)
        if len(updated_text) > 600:
            raise ValueError("INVALID_TEXT_LENGTH")

    target_status = new_status or cur_status
    allowed = {
        "DRAFT": {"DRAFT", "APPROVED"},
        "APPROVED": {"APPROVED", "SENT"},
        "SENT": {"SENT"},
    }
    if target_status not in allowed.get(cur_status, set()):
        raise ValueError(f"INVALID_TRANSITION:{cur_status}->{target_status}")

    publish_demo = is_demo and target_status == "APPROVED" and cur_status == "DRAFT"
    upd = cur.execute(
        """UPDATE communications_cache
        SET final_text = %s, status = %s, updated_at = now(),
            demo_approved_text = CASE WHEN %s THEN %s ELSE demo_approved_text END,
            demo_approved_at = CASE WHEN %s THEN now() ELSE demo_approved_at END
        WHERE msg_id = %s
        RETURNING msg_id, final_text, status, updated_at""",
        (updated_text, target_status, publish_demo, updated_text, publish_demo, msg_id),
    ).fetchone()
    if target_status == "APPROVED" and cur_status == "DRAFT":
        event(cur, "moderation", None, "approved")
    elif target_status == "SENT" and cur_status == "APPROVED":
        event(cur, "moderation", None, "sent")
    return {
        "message_id": upd[0],
        "body_text": upd[1],
        "status": upd[2],
        "updated_at": upd[3],
    }
