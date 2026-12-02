"""Generate 18 fictional BIFF8 .xls cards with the exact clinic layout (0 real PII)."""
import argparse
from datetime import date, timedelta
from pathlib import Path
import xlwt


def generate(folder: Path) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    services = [
        "Установка имплантата",
        "Контроль ортодонтического аппарата",
        "Лечение каналов",
        "Профессиональная гигиена",
        "Коронка временная",
        "Твин-блок",
        "Консультация",
        "Инфильтрационная анестезия",
        "Седация",
        "Удаление зуба",
        "Лечение кариеса",
        "Пластика десны",
        "Детская стоматология",
    ]
    comments = ["Неявка", "Перенос визита", "Гарантийный контроль", "Бесплатная консультация", "Справка"]
    for i in range(18):
        book = xlwt.Workbook()
        s = book.add_sheet("Визит")
        head = [
            ("№", 900001 + i),
            ("Дата визита", (date(2030, 1, 1) + timedelta(days=13 * i)).strftime("%d.%m.%Y")),
            ("Склад", "Учебный склад"),
            ("Фамилия", f"Демо {i % 12 + 1}"),
            ("Имя", "уЧЕБНОЕ-ИМЯ"),
            ("Пол", ""),
            ("Контрагент", "Тестовый контрагент"),
            ("Автор", "Автор демо"),
            ("Комментарий", comments[i - 13] if i >= 13 else ""),
        ]
        for r, (k, v) in enumerate(head):
            s.write(r, 0, k)
            s.write(r, 1, v)
        s.write(10, 0, "Товары и услуги")
        for j, k in enumerate(("Наименование", "Врач", "Количество", "Цена", "Сумма")):
            s.write(11, j, k)
        if i < 13:
            for j, v in enumerate((services[i], "Врач демо", 1, 1000 + 500 * i, 1000 + 500 * i)):
                s.write(12, j, v)
        path = folder / f"Демо {i + 1:02}.xls"
        book.save(str(path))
    return 18


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("folder", type=Path)
    print(generate(ap.parse_args().folder))
