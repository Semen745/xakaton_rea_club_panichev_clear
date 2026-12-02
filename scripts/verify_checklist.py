"""Local acceptance run against disposable PostgreSQL and a headless browser."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

import psycopg
from psycopg import sql
from playwright.sync_api import expect, sync_playwright

PROJECT = Path(__file__).resolve().parents[1]


def call(url, path, body=None):
    options = {} if body is None else {"data": json.dumps(body).encode(), "headers": {"Content-Type": "application/json"}}
    with urlopen(Request(url + "/api/" + path, **options), timeout=20) as res:
        return json.load(res)


def run_module(module, env, *args):
    subprocess.run([sys.executable, "-m", module, *args], check=True, cwd=PROJECT, env=env)


def verify_on_empty_database(env, test, *, init_schema=False):
    dbname = env["PGDATABASE"] + "_" + test.removeprefix("verify_")
    with psycopg.connect(autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
        try:
            if init_schema:
                with psycopg.connect(dbname=dbname) as db:
                    for script in ("schema.sql", "analytics_access.sql"):
                        db.execute((PROJECT / "backend" / "sql" / script).read_text(encoding="utf-8"))
            run_module("backend.tests." + test, {**env, "PGDATABASE": dbname})
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))


def browser_check(url, env, t):
    run_module("backend.tests.generate_synthetic_cards", env, str(t / "cards"))
    first, second = sorted((t / "cards").glob("*.xls"))[:2]
    with sync_playwright() as browser_api:
        executable = env.get("ILFA_TEST_BROWSER")
        browser = browser_api.chromium.launch(
            **({"executable_path": executable} if executable else {"channel": "chrome"})
        )
        page = browser.new_page(viewport={"width": 1500, "height": 950})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda item: errors.append(f"{item.text} [{item.location['url']}]") if item.type == "error" else None)
        page.on("response", lambda res: errors.append(f"{res.status} {res.url}") if res.status >= 400 else None)
        page.goto(url, wait_until="networkidle")
        page.get_by_role("heading", name="Показатели клиники").wait_for()
        page.get_by_text("Подробная аналитика", exact=True).click()
        select = page.get_by_label("Категория услуг")
        expect(select.locator("option")).to_have_count(13, timeout=15_000)
        for category in select.locator("option").evaluate_all("opts => opts.slice(1).map(x => x.value)"):
            with page.expect_response(lambda res: "/dashboard/overview?category=" in res.url) as response:
                select.select_option(category)
            assert response.value.ok
        page.get_by_role("button", name="Очередь и письма").click()
        page.get_by_role("button", name="Глазами пациента").click()
        page.get_by_role("heading", name="Глазами пациента").wait_for()
        page.get_by_role("heading", name="Последние визиты").wait_for()
        page.get_by_role("button", name="Вернуться к карточке администратора").click()
        page.get_by_role("button", name="Экономика и ROI").click()
        segment = page.get_by_label("Сегмент пациентов")
        segment.select_option("UNSEGMENTED")
        expect(page.get_by_role("term").filter(has_text="Бюджет кампании")).to_be_visible()
        page.get_by_role("button", name="Качество данных", exact=True).click()
        page.get_by_text("Пустые карточки", exact=True).wait_for()
        for file, name in ((first, "test.xls"), (second, "Визит № 999999.xls")):
            target = t / name
            shutil.copyfile(file, target)
            # Select one file through the picker, then exercise the actual drop event.
            started = monotonic()
            with page.expect_response(lambda res: "/api/etl/upload" in res.url, timeout=10_000) as result:
                if file == first:
                    page.locator('input[type=file]').first.set_input_files(target)
                else:
                    transfer = page.evaluate_handle(
                        """({name, bytes}) => { const items = new DataTransfer();
                        items.items.add(new File([new Uint8Array(bytes)], name)); return items; }""",
                        {"name": name, "bytes": list(target.read_bytes())},
                    )
                    page.get_by_role("heading", name="Загрузка выгрузок МИС").locator("..").dispatch_event(
                        "drop", {"dataTransfer": transfer},
                    )
            payload = result.value.json()
            assert result.value.ok and payload["new_visits"] == 1 and monotonic() - started < 10, payload
            expect(page.get_by_role("status").filter(has_text="Новых визитов: 1")).to_be_visible()
            print(name, payload["elapsed_seconds"], "s", flush=True)
        assert not errors, errors
        browser.close()
    print("Browser acceptance: all screens, 12 filters and both XLS filenames; no errors", flush=True)


def verify(env, t):
    with psycopg.connect(dbname=env["PGDATABASE"]) as connection:
        connection.execute((PROJECT / "backend/sql/analytics_access.sql").read_text(encoding="utf-8"))
        for table in ("visit_raw_private", "patient_contacts_private"):
            try:
                with connection.transaction():
                    connection.execute("SET LOCAL ROLE ilfa_analytics_reader")
                    connection.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier("ilfa", table)))
            except psycopg.errors.InsufficientPrivilege:
                pass
            else:
                raise AssertionError(table)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    env["ILFA_TEST_API_URL"] = url
    web = (
        "from backend.app.main import app; from starlette.staticfiles import StaticFiles; import uvicorn; "
        "app.mount('/', StaticFiles(directory='frontend/dist', html=True)); "
        f"uvicorn.run(app, host='127.0.0.1', port={port}, access_log=False)"
    )
    with (t / "web.log").open("wb") as log:
        server = subprocess.Popen(
            [sys.executable, "-c", web], cwd=PROJECT, env=env, stdout=log, stderr=log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            for attempt in range(60):
                try:
                    assert call(url, "health")["status"] == "ok"
                    break
                except OSError:
                    if attempt == 59 or server.poll() is not None:
                        raise
                    sleep(0.25)
            run_module("unittest", env, "discover", "-s", "backend/tests", "-t", ".", "-p", "verify_*.py", "-v")
            overview = call(url, "dashboard/overview")
            portfolio = call(url, "dashboard/portfolio")
            assert portfolio["ml_metrics"]["catboost_ece"] is not None
            assert all(s["value_at_risk"] <= s["annual_revenue"] for s in portfolio["segments_rfm"])
            assert len(portfolio["categories"]) == 12
            allocated = 0
            for category in portfolio["categories"]:
                params = "?" + urlencode({"category": category["category"]})
                allocated += call(url, "dashboard/overview" + params)["value_at_risk_rub"]
                sliced = call(url, "dashboard/portfolio" + params)
                assert all(row["category"] == category["category"] for row in sliced["subcategories"])
                assert all(row["doctor_code"].startswith("D") and row["patients"] <= row["lines"] for row in sliced["doctors_top"])
            difference = abs(allocated - overview["value_at_risk_rub"])
            assert difference <= 1, (allocated, overview)
            assert call(url, "roi/simulate", {"audience": "top_risk"})["target_patients"] <= 500
            for patient in call(url, "patients/queue?limit=20")["items"]:
                detail = call(url, f"patients/{patient['patient_id']}")
                reasons = detail["top_shap_reasons"]
                assert len(reasons) == 3 and all(row["label_ru"] != row["feature"] for row in reasons)
            print(f"Category allocation difference: {difference:.2f} RUB; segment risk ceiling verified", flush=True)
            for test in ("verify_demo_isolation", "verify_clinic_audit", "verify_folder_upload", "verify_patient_identity", "verify_omnichannel"):
                verify_on_empty_database(env, test, init_schema=test == "verify_omnichannel")
            browser_check(url, env, t)
        finally:
            server.terminate()
            server.wait(timeout=10)
    for file in (t / "logs" / "pipeline.log", t / "web.log"):
        log = file.read_text(encoding="utf-8", errors="replace")
        assert all(marker not in log for marker in ("test@example.invalid", "Визит № 999999", "Демо пациент"))


if __name__ == "__main__":
    with TemporaryDirectory(dir=PROJECT.parent, prefix="qa-") as folder, psycopg.connect(autocommit=True) as admin:
        t = Path(folder)
        dbname = "ilfa_test_" + uuid4().hex[:10]
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
        env = {**os.environ, "PGDATABASE": dbname, "ILFA_ARTIFACTS_DIR": str(t / "artifacts"),
               "ILFA_DATA_DIR": str(t / "data"), "ILFA_LOG_DIR": str(t / "logs"), "LLM_BASE_URL": "",
               "LLM_API_KEY": "", "GIGACHAT_AUTH_KEY": "", "GIGACHAT_PREFILL_LIMIT": "0",
               "MESSAGING_DRY_RUN": "true", "MESSAGING_TEST_EMAILS": ""}
        env.pop("DATABASE_URL", None)
        env.pop("ML_ARTIFACTS_DIR", None)
        try:
            run_module("backend.app.ml.seed_demo", env)
            verify(env, t)
        except Exception:
            if (t / "web.log").exists():
                print((t / "web.log").read_text(encoding="utf-8", errors="replace")[-7500:])
            raise
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))
