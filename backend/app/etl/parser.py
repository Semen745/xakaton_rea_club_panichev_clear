"""Read one local visit card (.xls / .xlsx / .html). Error codes are safe for logs."""
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO, StringIO
from pathlib import Path
import re
from zipfile import ZipFile

from .classify import classify, norm


class InvalidCard(ValueError):
    pass


@dataclass
class Parsed:
    filename: str
    digest: str = ""
    fmt: str = ""
    error: str = ""
    card: dict | None = None


class TableReader(HTMLParser):
    """Simple rectangular HTML exports. Reject complex merged cells explicitly."""

    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        if tag in ("th", "td") and self.row is not None:
            if any(k in ("rowspan", "colspan") and v != "1" for k, v in attrs):
                raise InvalidCard("HTML_MERGED_CELL")
            self.cell = []
        if tag == "br" and self.cell is not None:
            self.cell.append(" ")

    def handle_data(self, text):
        if self.cell is not None:
            self.cell.append(text)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        if tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None


def sheets(data: bytes, result: Parsed):
    if data.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
        import xlrd

        result.fmt = "xls"
        book = xlrd.open_workbook(file_contents=data, logfile=StringIO(), on_demand=True)
        try:
            for sheet in book.sheets():
                yield [
                    [
                        xlrd.xldate_as_datetime(c.value, book.datemode)
                        if c.ctype == xlrd.XL_CELL_DATE
                        else c.value
                        for c in sheet.row(i)
                    ]
                    for i in range(sheet.nrows)
                ]
        finally:
            book.release_resources()
    elif data.startswith(b"PK"):
        result.fmt = "xlsx"
        from openpyxl import load_workbook

        with ZipFile(BytesIO(data)) as archive:
            if "xl/workbook.xml" not in archive.namelist():
                raise InvalidCard("UNKNOWN_ZIP")
        book = load_workbook(BytesIO(data), data_only=True, read_only=True, keep_links=False)
        try:
            for sheet in book:
                yield list(sheet.values)
        finally:
            book.close()
    else:
        if not data:
            raise InvalidCard("EMPTY_FILE")
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        try:
            html = data.decode(encoding)
        except UnicodeDecodeError:
            html = data.decode("cp1251", errors="replace")
        if not re.search(r"<(?:html|table)\b", html[:4096], re.I):
            raise InvalidCard("UNSUPPORTED_FORMAT")
        result.fmt = "html"
        reader = TableReader()
        reader.feed(html)
        reader.close()
        yield reader.rows


def cell(value) -> str:
    return "" if value is None else str(value).strip()


def format_first_name(value) -> str | None:
    return " ".join("-".join(p.capitalize() for p in word.split("-")) for word in cell(value).split()) or None


EMPTY_RULES = (
    ("NO_SHOW", re.compile(r"неявк|не\s+(?:приш[её]л|пришла|пришли|явил[асьия]+)")),
    ("CANCELLED_OR_RESCHEDULED", re.compile(r"отмен|перен[её]с|перенос|перезапис|заболел")),
    ("WARRANTY_OR_CONTROL", re.compile(r"гарант|контрол|осмотр|коррекц|снятие шв")),
    ("FREE_CONSULT", re.compile(r"консульт|бесплатн|план лечен")),
    ("PAYMENT_OR_DOCS", re.compile(r"оплат|справк|вычет|договор|документ")),
)


def empty_reason(comment: str | None) -> str:
    value = norm(comment or "")
    for code, pattern in EMPTY_RULES:
        if pattern.search(value):
            return code
    return "UNKNOWN_EMPTY"


def amount(value, code: str, money: bool = False) -> Decimal:
    raw = re.sub(r"\s", "", cell(value)).replace(",", ".")
    try:
        n = Decimal(raw)
        if not n.is_finite() or abs(n) >= 10**16:
            raise InvalidOperation()
        if money:
            n = n.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        return n
    except (ValueError, InvalidOperation):
        raise InvalidCard(code) from None


def visit_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(cell(value), fmt).date()
        except ValueError:
            pass
    raise InvalidCard("INVALID_DATE")


def patient_identifier(fields: dict) -> str | None:
    identifiers = set()
    for key in ("id пациента", "ид пациента", "код пациента", "идентификатор пациента", "patient_id"):
        value = fields.get(key)
        if not cell(value):
            continue
        if isinstance(value, (int, float)):
            if not float(value).is_integer() or not 0 <= value < 10**15:
                raise InvalidCard("PATIENT_IDENTITY_INVALID_ID")
            value = str(int(value))
        identifier = cell(value)
        if len(identifier) > 128 or any(ord(char) < 32 for char in identifier):
            raise InvalidCard("PATIENT_IDENTITY_INVALID_ID")
        identifiers.add(identifier)
    if len(identifiers) > 1:
        raise InvalidCard("PATIENT_IDENTITY_CONFLICTING_IDS")
    return next(iter(identifiers), None)


def birth_date(value, visit: date) -> date | None:
    if not cell(value):
        return None
    try:
        result = visit_date(value)
    except InvalidCard:
        raise InvalidCard("PATIENT_IDENTITY_INVALID_BIRTH_DATE") from None
    if result > min(visit, date.today()):
        raise InvalidCard("PATIENT_IDENTITY_INVALID_BIRTH_DATE")
    return result


def phone_number(value: str) -> str | None:
    digits = re.sub(r"[\s()+-]", "", value)
    if len(digits) == 11 and digits[:1] in ("7", "8"):
        digits = digits[1:]
    return "+7" + digits if re.fullmatch(r"[0-9]{10}", digits) else None


def label(value) -> str:
    return norm(cell(value)).strip(" :.")


ALIASES = {
    "name": ("наименование", "наименование услуги", "услуга"),
    "doctor": ("врач", "специалист"),
    "qty": ("количество", "кол-во"),
    "price": ("цена", "цена за единицу"),
    "total": ("сумма", "стоимость", "сумма со скидкой"),
}


def header(row) -> dict[str, int]:
    keys = [label(v) for v in row]
    return {
        field: next(i for i, key in enumerate(keys) if key in aliases)
        for field, aliases in ALIASES.items()
        if any(k in aliases for k in keys)
    }


def parse_sheet(rows) -> dict | None:
    hits = [(i, col) for i, row in enumerate(rows) if {"name", "qty", "price", "total"} <= (col := header(row)).keys()]
    if not hits:
        return None
    if len(hits) != 1:
        raise InvalidCard("MULTIPLE_TABLES")
    start, cols = hits[0]
    fields = {}
    for row in rows[:start]:
        values = [v for v in row if cell(v) != ""]
        if len(values) >= 2:
            fields[label(values[0])] = values[1]
    first = cell(fields.get("имя"))
    parts = [fields.get("фамилия"), first, fields.get("отчество")]
    fullname = norm(cell(fields.get("фио") or fields.get("пациент") or " ".join(cell(v) for v in parts if v)))
    if not fullname:
        raise InvalidCard("MISSING_PATIENT")
    raw_date = fields.get("дата визита", fields.get("дата"))
    if raw_date is None or raw_date == "":
        raise InvalidCard("MISSING_VISIT_DATE")
    date_value = visit_date(raw_date)
    phone = cell(fields.get("телефон") or fields.get("номер телефона"))
    gender = {"м": "M", "муж": "M", "мужской": "M", "ж": "F", "жен": "F", "женский": "F"}.get(
        label(fields.get("пол")), "U"
    )
    flags = set()
    if not phone_number(phone):
        flags.add("INVALID_PHONE" if phone else "MISSING_PHONE")
    if gender == "U":
        flags.add("UNKNOWN_GENDER")
    verified_phone_date = None
    if cell(verified_on := fields.get("дата подтверждения телефона")):
        try:
            candidate = visit_date(verified_on)
            if candidate <= date.today() and phone_number(phone):
                verified_phone_date = candidate
            else:
                flags.add("INVALID_PHONE_VERIFICATION_DATE")
        except InvalidCard:
            flags.add("INVALID_PHONE_VERIFICATION_DATE")
    lines = []
    reported = None
    ended = False
    for ix, row in enumerate(rows[start + 1 :], start + 2):
        if not any(cell(v) for v in row):
            continue
        if ended:
            raise InvalidCard("DATA_AFTER_TOTAL")

        def val(key):
            j = cols.get(key, len(row))
            return row[j] if j < len(row) else None

        name = cell(val("name"))
        if label(name) in ("итог", "итого", "всего", "итого к оплате"):
            reported = amount(val("total"), "INVALID_REPORTED_TOTAL", True)
            ended = True
            continue
        if not name:
            flags.add("MISSING_SERVICE_NAME")
            name = "[Без наименования]"
        qty = amount(val("qty"), "INVALID_QTY")
        price = amount(val("price"), "INVALID_PRICE", True)
        total = amount(val("total"), "INVALID_LINE_TOTAL", True)
        if (price * qty).quantize(Decimal(".01"), rounding=ROUND_HALF_UP) != total:
            flags.add("QTY_PRICE_DIFF")
        if not total:
            flags.add("ZERO_LINE")
        elif total < 0:
            flags.add("NEGATIVE_LINE")
        lines.append((ix, name, classify(name)[0], cell(val("doctor")) or None, qty, price, total))
    total = sum((line[-1] for line in lines), Decimal(0)) if lines else None
    if not lines:
        flags.add("NO_SERVICE_ROWS")
    if reported is not None and reported != total:
        flags.add("HEADER_TOTAL_DIFF")
    raw = {
        "warehouse": fields.get("склад"),
        "contractor": fields.get("контрагент"),
        "author": fields.get("автор"),
        "comment": fields.get("комментарий"),
        "header": [list(row) for row in rows[:start]],
    }
    return {
        "name": fullname,
        "first": format_first_name(first),
        "phone": phone_number(phone),
        "external_id": patient_identifier(fields),
        "identity_source": norm(cell(fields.get("источник мис"))),
        "birth_date": birth_date(fields.get("дата рождения"), date_value),
        "phone_verified_on": verified_phone_date,
        "gender": gender,
        "raw": raw,
        "empty_reason": empty_reason(raw["comment"]) if not lines else None,
        "date": date_value,
        "number": cell(fields.get("no") or fields.get("№")).removesuffix(".0") or None,
        "total": total,
        "reported": reported,
        "lines": lines,
        "flags": sorted(flags),
    }


def parse_file(path: Path | str) -> Parsed:
    path = Path(path)
    result = Parsed(path.name)
    try:
        data = path.read_bytes()
        result.digest = sha256(data).hexdigest()
        cards = [card for rows in sheets(data, result) if (card := parse_sheet(rows)) is not None]
        if len(cards) != 1:
            raise InvalidCard("MULTIPLE_CARDS" if cards else "NO_SERVICE_HEADER")
        result.card = cards[0]
    except InvalidCard as error:
        result.error = str(error)
    except OSError:
        result.error = "READ_ERROR"
    except ImportError:
        raise
    except Exception:
        result.error = "DAMAGED_OR_UNREADABLE"
    return result
