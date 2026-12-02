"""Run only on an empty, disposable database named ilfa_test_*."""
import asyncio
from datetime import date
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import BackgroundTasks, UploadFile
from openpyxl import Workbook

from backend.app.db import connect, ensure_schema
from backend.app.etl.etl import run
from backend.app.routers.etl import etl_logs, upload_folder
from backend.app.routers.omnichannel import Contact, contacts, import_contacts, save


def write_card(path, *, name="Тестов Тест", pid=None, birthday=None,
               phone=None, verified=None, visit="2026-03-12", source=None):
    book = Workbook()
    for title, value in (
        ("ФИО", name), ("Дата визита", visit), ("ID пациента", pid),
        ("Дата рождения", birthday), ("Телефон", phone),
        ("Дата подтверждения телефона", verified), ("Источник МИС", source),
    ):
        if value is not None:
            book.active.append([title, value])
    book.active.append(["Наименование", "Количество", "Цена", "Сумма"])
    book.active.append(["Осмотр", 1, 500, 500])
    book.save(path)
    book.close()
    return path


def verify():
    assert os.environ["PGDATABASE"].startswith("ilfa_test_")
    with connect() as db, db.cursor() as cur:
        ensure_schema(cur)
        cur.execute("ALTER TABLE patients ADD CONSTRAINT patients_full_name_norm_key UNIQUE (full_name_norm)")
        legacy_id = cur.execute(
            "INSERT INTO patients (full_name_norm, phone_norm) VALUES ('старый пациент', '+70000000009') RETURNING patient_id"
        ).fetchone()[0]
        cur.execute(
            """INSERT INTO visits (source_filename, source_sha256, visit_date, patient_id)
               VALUES ('legacy-test', 'legacy-test', '2020-01-01', %s)""", (legacy_id,),
        )
        ensure_schema(cur)
        ensure_schema(cur)

    a, b, manual = "+70000000001", "+70000000002", "+70000000003"
    with TemporaryDirectory() as scratch, patch("backend.app.etl.etl.event"), patch("backend.app.routers.etl.event"):
        folder = Path(scratch)
        def ingest(filename, **values):
            return run(write_card(folder / filename, **values))

        birthday = "1990-02-13"
        assert ingest("first.xlsx", pid="0001", birthday=birthday, phone=a, verified="2025-01-01")["new_visits"] == 1
        assert ingest("second.xlsx", pid="0002", birthday=birthday, phone=b)["new_visits"] == 1
        assert ingest("other-source.xlsx", pid="0001", birthday=birthday, source="Другой источник")["new_visits"] == 1
        assert ingest("ambiguous.xlsx", birthday=birthday)["new_visits"] == 1
        assert ingest("by-phone.xlsx", phone=b, visit="2026-03-10")["new_visits"] == 1
        assert ingest("name-only.xlsx", visit="2026-03-11")["new_visits"] == 1
        assert ingest("external-id.xlsx", pid="0001", birthday="1989-02-13")["new_visits"] == 1
        assert ingest("legacy.xlsx", name="Старый пациент", pid="0040")["new_visits"] == 1

        with connect() as db:
            group = db.execute(
                """SELECT patient_id, external_patient_id FROM patients
                   WHERE identity_source = 'ilfa-mis' AND full_name_norm = 'тестов тест'
                   ORDER BY external_patient_id"""
            ).fetchall()
            assert [row[1] for row in group] == ["0001", "0002"]
            first_id = group[0][0]
            for filename, expected in {
                "ambiguous.xlsx": first_id, "by-phone.xlsx": group[1][0],
                "name-only.xlsx": first_id, "external-id.xlsx": first_id, "legacy.xlsx": legacy_id,
            }.items():
                assert db.execute("SELECT patient_id FROM visits WHERE source_filename = %s", (filename,)).fetchone()[0] == expected
        assert contacts(first_id)["phone"] == a
        assert not contacts(group[1][0]).get("phone")

        assert ingest("newer.xlsx", pid="0001", phone=b, verified="2026-01-01", visit="2026-03-13")["new_visits"] == 1
        assert ingest("stale.xlsx", pid="0001", phone=a, verified="2025-08-01", visit="2026-03-14")["new_visits"] == 1
        assert ingest("unverified.xlsx", pid="0001", phone=a, visit="2026-03-15")["new_visits"] == 1
        assert contacts(first_id)["phone"] == b
        save(first_id, Contact(phone=manual))
        assert ingest("after-manual.xlsx", pid="0001", phone=a, verified="2026-02-01", visit="2026-03-16")["new_visits"] == 1
        assert contacts(first_id)["phone"] == manual
        with connect() as db:
            phone = db.execute(
                "SELECT phone_norm, phone_verified_on FROM patients WHERE patient_id = %s", (first_id,),
            ).fetchone()
            assert phone == (a, date(2026, 2, 1))
            assert db.execute("SELECT patient_id FROM visits WHERE source_filename = 'legacy-test'").fetchone()[0] == legacy_id

        assert ingest("fallback.xlsx", name="Примеров Пример", birthday=birthday)["new_visits"] == 1
        assert ingest("fallback-next.xlsx", name="Примеров Пример", birthday=birthday, visit="2026-03-16")["new_visits"] == 1
        assert ingest("fallback-linked.xlsx", name="Примеров Пример", birthday=birthday, pid="0010", visit="2026-03-17")["new_visits"] == 1
        with connect() as db:
            assert db.execute(
                """SELECT p.external_patient_id, count(*) FROM visits JOIN patients p USING (patient_id)
                   WHERE p.full_name_norm = 'примеров пример' GROUP BY 1"""
            ).fetchall() == [("0010", 3)]
        assert run(folder / "fallback-linked.xlsx")["statuses"] == {"SKIPPED": 1}

        csv = BytesIO("full_name,email\nТестов Тест,test@example.invalid\n".encode())
        counts = asyncio.run(import_contacts(UploadFile(csv, filename="contacts.csv")))
        assert counts == {"matched": 0, "updated": 0, "skipped": 1, "errors": 0}

        unknown = write_card(folder / "upload-unknown.xlsx", name="Новый пациент")
        upload = UploadFile(BytesIO(unknown.read_bytes()), filename=unknown.name)
        batch = upload_folder(BackgroundTasks(), [upload])
        assert batch["identity_review"] == 0 and batch["new_visits"] == 1
        latest = etl_logs()["batches"][0]
        assert latest["identity_review"] == 0 and latest["batch_id"] == batch["batch_id"]

    print("PASS identity keys, soft cascade, no-ID import, stable reimport and phone protections")


if __name__ == "__main__":
    verify()
