"""Run against the isolated demo: ILFA_TEST_API_URL=http://127.0.0.1:3045 python frontend/verify_spa.py."""
import os
import re

from playwright.sync_api import expect, sync_playwright


if __name__ == "__main__":
    base = os.environ["ILFA_TEST_API_URL"]
    token = os.environ["ILFA_TEST_ADMIN_TOKEN"]
    with sync_playwright() as playwright:
        launch = {}
        if executable := os.getenv("ILFA_TEST_BROWSER"):
            launch["executable_path"] = executable
        browser = playwright.chromium.launch(**launch)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        navigations = []
        page.on("request", lambda request: navigations.append(request.url) if request.is_navigation_request() else None)
        page.goto(f"{base.rstrip('/')}/?horizon=180")
        page.get_by_role("button", name="Очередь и письма").click()
        risks = page.locator(".queue-person .q-risk")
        expect(risks.first).to_contain_text("%")
        expect(page.get_by_label("Горизонт прогноза")).to_have_value("90")
        page.get_by_label("Порядок очереди").select_option("risk_high")
        expect(page.get_by_label("Горизонт прогноза").locator("option[value='180']")).to_have_count(0)
        page.get_by_label("Горизонт прогноза").select_option("30")
        expect(page.locator(".q-sections > header")).to_contain_text("30 дн.")
        page.locator(".queue-person").nth(2).click()
        title = page.locator(".q-sections h2")
        patient = title.inner_text()
        expect(title).to_contain_text("#")
        queue = page.locator(".q-people")
        queue.evaluate("(list) => { list.scrollTop = 160; }")
        list_scroll = queue.evaluate("(list) => list.scrollTop")
        assert list_scroll > 0
        page.locator(".ilfa-mark").click()
        expect(title).to_have_text(patient)
        page.get_by_role("button", name="Показатели", exact=True).click()
        page.get_by_text("Качество прогноза на демоданных", exact=True).click()
        expect(page.get_by_role("columnheader", name="ROC-AUC")).to_be_visible()
        page.get_by_role("button", name="Экономика и ROI").click()
        expect(page.get_by_role("heading", name="Экономика и ROI")).to_be_visible()
        page.get_by_role("button", name="Качество данных").click()
        expect(page.get_by_role("heading", name="Журнал загрузок")).to_be_visible()
        page.get_by_role("button", name="Очередь и письма").click()
        expect(title).to_have_text(patient)
        expect(page.get_by_label("Горизонт прогноза")).to_have_value("30")
        expect(page.get_by_label("Порядок очереди")).to_have_value("risk_high")
        assert queue.evaluate("(list) => list.scrollTop") == list_scroll
        page.get_by_label("Поиск пациента").fill("НесуществующееИмя")
        expect(page.get_by_role("status").get_by_text("Пациенты не найдены")).to_be_visible()
        expect(title).to_have_text(patient)
        page.get_by_label("Поиск пациента").clear()

        page.get_by_role("button", name="Настройки клиники").click()
        dialog = page.get_by_role("dialog")
        dialog.locator('input[type="password"]').fill(token)
        dialog.get_by_role("button", name="Открыть настройки").click()
        booking = dialog.get_by_label("Ссылка записи")
        booking.fill("http://example.invalid")
        dialog.get_by_role("button", name="Сохранить настройки").click()
        expect(booking).to_have_attribute("aria-invalid", "true")
        booking.fill(" https://ilfa-dent.ru/lechenie#booking ")
        dialog.get_by_label("Telegram-канал (необязательно)").clear()
        dialog.get_by_role("button", name="Сохранить настройки").click()
        expect(dialog.get_by_text("Сохранено")).to_be_visible()
        dialog.get_by_role("button", name="Закрыть настройки").click()
        expect(title).to_have_text(patient)

        page.get_by_role("button", name=re.compile("^(Обновить черновик|Подготовить черновик|Подготовить новое письмо)$")).click()
        expect(page.get_by_text("Черновик готов.")).to_be_visible()
        editor = page.get_by_label("Текст напоминания")
        expect(editor).to_have_value(re.compile(r"https://ilfa-dent\.ru/lechenie#booking$"))
        editor.fill("Приглашаем согласовать время визита.\n\nС уважением,\nклиника «Ильфа»")
        expect(page.get_by_role("button", name="Сохранить правки")).to_have_count(0)
        page.get_by_role("button", name="Одобрить напоминание").click()
        expect(page.get_by_text("Напоминание одобрено.", exact=True)).to_be_visible()
        page.get_by_text("Контакты и каналы связи", exact=True).click()
        expect(page.get_by_label("Телефон", exact=True)).to_be_visible()
        expect(page.get_by_label("Отключить напоминания в Telegram")).to_be_visible()
        expect(page.get_by_label("Email", exact=True)).to_have_count(0)
        expect(page.get_by_label("Куда отправить", exact=True)).to_have_count(0)
        expect(editor).to_have_value(re.compile(r"Приглашаем согласовать время визита\."))
        expect(title).to_have_text(patient)
        assert len(navigations) == 1, navigations
        print("PASS SPA: one navigation, stable patient and filters, settings and approval with edited text")
        browser.close()
