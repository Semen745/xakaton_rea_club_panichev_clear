# Контракт FastAPI

Все маршруты реализованы в `backend/app/routers/` и задокументированы в Swagger (`/docs`).

| Метод и путь | Роутер | Назначение |
|---|---|---|
| `GET /api/dashboard/overview` | `dashboard.py` | KPI-карточки (выручка, визиты, средний платный чек, пустые %, VaR 90д) и динамика по месяцам |
| `GET /api/dashboard/portfolio` | `dashboard.py` | ABC 12 категорий, этапы `service_subcategory`, причины пустых карточек, RFM-сегменты, топ врачей `D001+`, ассоциации |
| `GET /api/patients/queue` | `patients.py` | Приоритетная очередь коммуникаций с фильтрами `trigger`, `segment`, `min_risk`, `limit` |
| `GET /api/patients/{patient_id}` | `patients.py` | Карточка администратора с оценками риска на 30, 90 и 180 дней, расходами, факторами, следующим шагом и историей |
| `POST /api/patients/{patient_id}/draft` | `messages.py` | Генерация / кэш заботливого обращения (в LLM строго `[ИМЯ]`, без ПДн; 7 офлайн fallback-шаблонов) |
| `PATCH /api/messages/{msg_id}` | `messages.py` | Редактирование и строгая модерация `DRAFT → APPROVED → SENT` с фильтром стоп-слов |
| `POST /api/etl/upload` | `etl.py` | Загрузка `.xls`/`.xlsx`/`.zip` через Drag&Drop с автозапуском ETL + аналитики + ML + черновиков |
| `GET /api/etl/logs` | `etl.py` | Партии `etl_audit_log`, статус `watcher`, свежесть витрины и безопасные события `pipeline_events` |
| `POST /api/roi/simulate` | `roi.py` | Сценарный расчёт ROI (консервативный / базовый / оптимистичный) по реальной аудитории БД |
| `GET /api/demo/patients/{patient_id}` | `demo.py` | Одобренное напоминание, до пяти визитов с категориями и состояние заявки вымышленного пациента |
| `POST /api/demo/patients/{patient_id}/appointments` | `demo.py` | Создание одной заявки на пациента. Повтор сохраняет исходное время заявки |
| `GET /api/demo/appointments` | `demo.py` | Список демо-заявок для раздела «Очередь и письма» |

Оценки риска и суммы доступны в маршруте карточки администратора. Маршруты предпросмотра и записи возвращают `404` для пациентов вне демо.
