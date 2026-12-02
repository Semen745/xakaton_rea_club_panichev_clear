# Пилот напоминаний клиники «Ильфа» (90 дней)

Модуль `backend.app.pilot` делит утверждённый список пациентов (`eligible.csv`) на две рандомизированные группы (`reminder` и `control`) и оценивает добавочный эффект напоминаний (возвраты, визиты и чистую маржу на 100 пациентов) по итогам 90-дневного наблюдения.

```powershell
python -m backend.app.pilot assign --eligible eligible.csv --scenario ortho_control --assignment-date 2026-12-01 --seed 41 --output assignment.csv
python -m backend.app.pilot analyse --assignment assignment.csv --outcomes outcomes.csv --data-through 2027-03-01
```
