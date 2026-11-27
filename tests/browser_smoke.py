"""Run with python3 -B tests/browser_smoke.py, optionally with --base-url."""

import argparse
from pathlib import Path
import re
import sys
from threading import Thread

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from softline.__main__ import service
from softline.app import create_server


def set_scenario(page, profile, scenario):
    page.get_by_role("button", name="Демо-режим", exact=True).click()
    settings = page.get_by_role("dialog", name="Демо-режим")
    settings.get_by_label("Профиль клиента").select_option(profile)
    settings.get_by_label("Сценарий").select_option(scenario)
    settings.get_by_role("button", name="Применить").click()
    expect(settings).to_be_hidden()


def smoke(browser, base_url):
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    response = page.goto(base_url)
    assert response and response.ok, "The cabinet must load at /"
    main = page.get_by_role("main")
    cards = main.locator(".offer")
    assistant = page.get_by_role("dialog", name="Помощник Softline")
    close_assistant = assistant.get_by_role("button", name="Закрыть помощника")
    expect(cards).to_have_count(3)
    expect(main.get_by_text("Из каталога", exact=False)).to_be_visible()

    main.get_by_role("link", name="Все покупки").click()
    main.get_by_role("button", name=re.compile("Учёт ресурсов")).click()
    expect(page.get_by_role("dialog").get_by_text("Windows")).to_be_visible()
    page.get_by_role("button", name="Закрыть детали").click()

    page.get_by_role("link", name="Рекомендации", exact=True).click()
    main.get_by_text("Граф связей и причины исключений").click()
    graph = main.locator(".graph")
    expect(graph.get_by_text("Товар недоступен")).to_be_visible()
    source = graph.get_by_role("link", name="Источник").first.get_attribute("href")
    assert source and page.request.get(source).ok, "The evidence link must resolve"

    cards.first.get_by_role("button", name="Почему?").click()
    expect(assistant.get_by_text("Подтверждающие факты")).to_be_visible(timeout=15000)
    expect(assistant.get_by_text(re.compile("Стоимость"))).to_be_visible()
    close_assistant.click()

    main.get_by_role("button", name="Сравнить варианты").click()
    expect(assistant.get_by_text(re.compile("Шлюз обмена данными"))).to_be_visible(timeout=15000)
    close_assistant.click()

    set_scenario(page, "b2b", "price_change")
    old_ref = cards.first.get_attribute("data-offer-ref")
    old_price = cards.first.locator(".price").inner_text()
    cards.first.get_by_role("button", name="Почему?").click()
    expect(assistant.get_by_text(re.compile("Условия предложения изменились"))).to_be_visible()
    expect(cards).to_have_count(2)
    expect(main.locator(f'[data-offer-ref="{old_ref}"]')).to_have_count(0)
    assistant.get_by_role("button", name="Обновить рекомендации").click()
    close_assistant.click()
    expect(cards).to_have_count(3)
    expect(cards.first.locator(".price")).not_to_have_text(old_price)

    set_scenario(page, "b2c", "source_down")
    expect(cards).to_have_count(2)
    main.get_by_role("button", name="Сравнить варианты").click()
    expect(assistant.get_by_text(re.compile("Источник условий недоступен"))).to_be_visible()
    expect(cards).to_have_count(0)
    close_assistant.click()

    set_scenario(page, "b2c", "reset")
    expect(cards).to_have_count(2)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Horizontal overflow"

    set_scenario(page, "empty", "reset")
    expect(main.get_by_text("Пока нет подходящих предложений")).to_be_visible()
    page.get_by_role("link", name="Мои покупки").click()
    expect(main.get_by_text("Покупок пока нет")).to_be_visible()
    assert not errors, errors
    page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", help="Use an existing server with the standard synthetic fixture")
    options = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            if options.base_url:
                smoke(browser, options.base_url)
            else:
                with create_server(service(False), port=0) as server:
                    worker = Thread(target=server.serve_forever, daemon=True)
                    worker.start()
                    try:
                        smoke(browser, f"http://127.0.0.1:{server.server_port}/")
                    finally:
                        server.shutdown()
                        worker.join()
        finally:
            browser.close()
    print("Browser smoke passed.")


if __name__ == "__main__":
    main()
