"""Synthetic parser and classifier regression checks (no real case files or DB needed)."""
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from openpyxl import Workbook

from backend.app.etl.classify import ANEST, DIAG, ENDO, IMPL, KIDS, ORTH, OTHER, PROS, classify, classify_subcategory
from backend.app.etl.parser import empty_reason, format_first_name, parse_file, parse_sheet, phone_number


def fixture(path: Path, rows=None, name="ТЕСТ Ё", phone="", patient_id="qa-0001"):
    grid = [
        ["Служебная строка"],
        ["Дата визита", date(2030, 1, 2)],
        ["Имя", name],
        ["Телефон", phone],
        ["ID пациента", patient_id],
        ["Пол", "Жен"],
        [],
        ["Количество", "Наименование", "Цена", "Сумма", "Врач"],
    ]
    grid += rows if rows is not None else [[2, "Тестовая пломба", 50, 90, ""], [1, "Возврат", -10, -10, ""]]
    book = Workbook()
    for row in grid:
        book.active.append(row)
    book.save(path)


class ParserTests(unittest.TestCase):
    def test_v2_raw_and_reasons(self):
        self.assertEqual(format_first_name(" уЧЕБНОЕ-ИМЯ "), "Учебное-Имя")
        h = [
            ["Дата", "01.01.2030"], ["Имя", "дЕМО"], ["Автор", "Тестовый автор"],
            ["Склад", ""], ["Контрагент", "Демо"], ["Комментарий", " Не пришла "], ["Новая метка", " x "],
        ]
        c = parse_sheet(h + [["Наименование", "Цена", "Количество", "Сумма"]])
        self.assertEqual(c["raw"]["header"], h)
        self.assertEqual(c["raw"]["comment"], " Не пришла ")
        self.assertEqual(c["empty_reason"], "NO_SHOW")
        for comment, code in [
            ("отмена", "CANCELLED_OR_RESCHEDULED"),
            ("контроль", "WARRANTY_OR_CONTROL"),
            ("консультация", "FREE_CONSULT"),
            ("договор", "PAYMENT_OR_DOCS"),
            ("", "UNKNOWN_EMPTY"),
        ]:
            self.assertEqual(empty_reason(comment), code)

    def test_v2_classification(self):
        for name, cat in [
            ("Инфильтрационная анестезия", ANEST),
            ("Аппарат Motion", ORTH),
            ("Моделирование зуба", PROS),
            ("Коллагеновая мембрана", IMPL),
            ("Наложение кальцийсодержащего препарата", ENDO),
            ("Изоляция системой Cofferdam", OTHER),
            ("OptraGate", OTHER),
            ("Оплата за родственника", OTHER),
        ]:
            self.assertEqual(classify(name)[0], cat)
        for name, cat, stage in [
            ("Активация брекетов", ORTH, "Активация и контроль"),
            ("Снятие брекетов", ORTH, "Снятие и ретенция"),
            ("Твин-блок", ORTH, "Детская аппаратура"),
            ("Формирователь десны", IMPL, "Формирователь или абатмент"),
            ("Временная коронка", PROS, "Временная конструкция"),
        ]:
            self.assertTrue(classify_subcategory(name, cat).endswith(stage))

    def test_disguised_xlsx(self):
        with TemporaryDirectory() as directory:
            p = Path(directory) / "sample.xls"
            fixture(p)
            r = parse_file(p)
            self.assertEqual((r.fmt, r.error, r.card["name"], r.card["total"]), ("xlsx", "", "тест е", Decimal("80")))
            self.assertIn("NEGATIVE_LINE", r.card["flags"])
            self.assertIn("QTY_PRICE_DIFF", r.card["flags"])

    def test_disguised_html(self):
        with TemporaryDirectory() as directory:
            p = Path(directory) / "sample.xls"
            p.write_bytes(
                (
                    "<table><tr><td>Дата</td><td>02.01.2030</td></tr><tr><td>ФИО</td><td>ТЕСТ</td></tr>"
                    "<tr><td>Наименование</td><td>Цена</td><td>Количество</td><td>Сумма</td></tr>"
                    "<tr><td>Осмотр</td><td>10,50</td><td>1</td><td>10,50</td></tr>"
                    "<tr><td>Итого</td><td></td><td></td><td>10,50</td></tr></table>"
                ).encode("cp1251")
            )
            r = parse_file(p)
            self.assertEqual((r.fmt, r.error, r.card["reported"], len(r.card["lines"])), ("html", "", Decimal("10.50"), 1))

    def test_empty_unnamed_damaged(self):
        with TemporaryDirectory() as directory:
            p = Path(directory) / "case.xls"
            fixture(p, [])
            self.assertIsNone(parse_file(p).card["total"])
            fixture(p, [[1, None, 0, 0, ""]])
            self.assertIn("MISSING_SERVICE_NAME", parse_file(p).card["flags"])
            fixture(p, [[1, "Осмотр", 0, "н/д", ""]])
            self.assertEqual(parse_file(p).error, "INVALID_LINE_TOTAL")
            p.write_bytes(b"")
            self.assertEqual(parse_file(p).error, "EMPTY_FILE")
            p.write_bytes(bytes.fromhex("D0CF11E0A1B11AE1") + bytes(192))
            self.assertEqual(parse_file(p).error, "DAMAGED_OR_UNREADABLE")

    def test_phone_category(self):
        self.assertEqual(phone_number("8 (000) 000-00-00"), "+70000000000")
        self.assertIsNone(phone_number("нет телефона"))
        for name, expected in [
            ("Консультация ортодонта", DIAG),
            ("Элайнеры", ORTH),
            ("Лечение молочного зуба", KIDS),
            ("Коронка на импланте", PROS),
            ("Установка имплантата", IMPL),
            ("Седация", ANEST),
            ("Неизвестная позиция", OTHER),
        ]:
            self.assertEqual(classify(name)[0], expected)


if __name__ == "__main__":
    unittest.main()
