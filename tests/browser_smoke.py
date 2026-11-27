"""Run with python3 -B tests/browser_smoke.py, optionally with --base-url."""

import argparse
from pathlib import Path
import re
import sys
from threading import Thread
from urllib.parse import urlsplit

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
    expect(assistant.locator(".bubble > p").filter(has_text="Шлюз обмена данными")).to_be_visible(timeout=15000)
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


def catalog_offer_smoke(browser, base_url, *, agent_tools=False):
    page = browser.new_page(base_url=base_url, viewport={"width": 1440, "height": 1000})
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def endpoint(path):
        return lambda response: urlsplit(response.url).path == path

    try:
        with page.expect_response(endpoint("/api/recommendations")) as shown:
            page.goto(base_url)
        recommendation = shown.value.json()
        catalog = next(row for row in recommendation["cards"] if row["offer_id"] == "offer-b2b-audit")
        hybrid = next(row for row in recommendation["cards"] if row["offer_id"] == "offer-b2b-backup")
        assert catalog["item_id"] is None
        assert {"co_purchase", "sequential_purchase", "tfidf_title"} <= set(hybrid["sources"])

        main = page.get_by_role("main")
        assistant = page.get_by_role("dialog", name="Помощник Softline")
        card = main.locator(f'[data-offer-ref="{catalog["offer_ref"]}"]')
        expect(card.get_by_text("Из каталога", exact=False)).to_be_visible()
        with page.expect_response(endpoint("/explanations")) as answer:
            card.get_by_role("button", name="Почему?").click()
        assert answer.value.request.post_data_json == {"intent": "why", "offer_ref": catalog["offer_ref"]}
        explanation = answer.value.json()
        assert explanation["status"] == "ok"
        assert explanation["evidence_ids"] == [f"{catalog['offer_id']}:{catalog['version']}"]
        expect(assistant.locator(".bubble > p").filter(has_text=catalog["fact"])).to_be_visible()
        if agent_tools:
            assert not explanation["fallback"]
            assert [(row["name"], row["offer_id"]) for row in explanation["tool_trace"]] == [
                ("check_offer", catalog["offer_id"]), ("get_offer_evidence", catalog["offer_id"]),
            ]
        assistant.get_by_role("button", name="Закрыть помощника").click()

        snapshot = page.request.post("/api/demo/snapshot",
                                     data={"action": "price_change", "offer_ref": catalog["offer_ref"]})
        assert snapshot.ok
        with page.expect_response(endpoint("/explanations")) as stale:
            card.get_by_role("button", name="Почему?").click()
        stale_answer = stale.value.json()
        assert stale_answer["status"] == "changed"
        assert stale_answer["remove_offer_refs"] == [catalog["offer_ref"]]
        if agent_tools:
            tool, = stale_answer["tool_trace"]
            assert tool["offer_status"] == "price_changed" and float(tool["amount_decimal"]) == 3350
        expect(assistant.get_by_text("Условия предложения изменились. Обновите подбор.")).to_be_visible()
        expect(card).to_have_count(0)
        expect(main.locator(".offer")).to_have_count(2)

        with page.expect_response(endpoint("/api/recommendations")) as refreshed:
            assistant.get_by_role("button", name="Обновить рекомендации").click()
        new_catalog = next(row for row in refreshed.value.json()["cards"] if row["offer_id"] == catalog["offer_id"])
        assert new_catalog["item_id"] is None and new_catalog["amount"] == 3350
        assert new_catalog["offer_ref"] != catalog["offer_ref"]
        assistant.get_by_role("button", name="Закрыть помощника").click()
        new_card = main.locator(f'[data-offer-ref="{new_catalog["offer_ref"]}"]')
        expect(new_card.locator(".price")).to_contain_text(re.compile(r"3\s*350"))
        expect(main.locator(".offer")).to_have_count(3)
        assert not errors, errors
        return explanation, stale_answer
    finally:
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
                catalog_offer_smoke(browser, options.base_url)
            else:
                with create_server(service(False), port=0) as server:
                    worker = Thread(target=server.serve_forever, daemon=True)
                    worker.start()
                    try:
                        base_url = f"http://127.0.0.1:{server.server_port}/"
                        smoke(browser, base_url)
                        catalog_offer_smoke(browser, base_url)
                    finally:
                        server.shutdown()
                        worker.join()
        finally:
            browser.close()
    print("Browser smoke passed.")


if __name__ == "__main__":
    main()
