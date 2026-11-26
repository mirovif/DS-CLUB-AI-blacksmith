"""Run with `py -3.14 tests/browser_smoke.py [--base-url http://127.0.0.1:8000]`."""

import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1] / "softline"
STAMP = "2026-11-26T09:00:00Z"
SOURCE = "/evidence/catalog-training"
PROFILES = [
    {"id": "business", "name": "Пример компании", "group": "B2B", "organization_type": "legal_entity"},
    {"id": "individual", "name": "Пример покупателя", "group": "B2C", "organization_type": "individual"},
    {"id": "empty", "name": "Без покупок", "group": "B2C", "organization_type": "individual"},
]


class QuietStaticHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            self.path = "/static/index.html"
        super().do_GET()

    def log_message(self, *_):
        pass


def mock_api(page):
    state = {"profile": PROFILES[0], "version": 1, "down": False, "impressions": []}

    def recommendations():
        profile = state["profile"]
        purchases = [] if profile["id"] == "empty" else [{"item_id": "anchor", "name": "Учебная лицензия"}]
        cards = []
        if purchases and not state["down"]:
            count = 2 if profile["group"] == "B2B" else 1
            for index in range(count):
                cards.append({
                    "offer_ref": f"mock-offer-{index}-{state['version']}",
                    "offer_id": f"offer-{index}", "name": f"Учебный модуль {index + 1}",
                    "sku": f"SKU-{index}", "item_id": "followup" if index else None,
                    "anchor_item_ids": ["anchor"], "relation_type": "complement",
                    "fact": "Дополняет работу с документами.", "source_url": SOURCE,
                    "checked_at": STAMP, "amount": 13000 if state["version"] == 2 else 12500,
                    "available": True, "currency": "RUB", "version": str(state["version"]),
                    "organization_types": [profile["organization_type"]],
                })
        nodes = [{"id": "anchor:anchor", "label": "Учебная лицензия", "kind": "anchor"}]
        nodes += [{"id": f"offer:{card['offer_id']}", "label": card["name"], "kind": "offer"} for card in cards]
        nodes += [{"id": "offer:rejected", "label": "Несовместимый модуль", "kind": "offer"}]
        edges = [
            {"from": "anchor:anchor", "to": f"offer:{card['offer_id']}", "accepted": True, "label": "complement", "source_url": SOURCE}
            for card in cards
        ]
        edges.append({"from": "anchor:anchor", "to": "offer:rejected", "accepted": False,
                      "label": "complement", "reason_code": "incompatible_release", "source_url": SOURCE})
        return {
            "profile": {**profile, "purchases": purchases}, "cards": cards, "decision_id": "mock-decision",
            "graph": {"nodes": nodes, "edges": edges},
            "rejected": [{"offer_id": "rejected", "name": "Несовместимый модуль", "reason_code": "incompatible_release"}],
        }

    def handle(route):
        request = route.request
        path = request.url.partition("127.0.0.1:")[2].partition("/")[2]
        payload = request.post_data_json if request.method == "POST" else None
        if path == "api/profiles" and request.method == "GET":
            result = {"profiles": PROFILES}
        elif path == "api/session" and request.method == "POST":
            state["profile"] = next(profile for profile in PROFILES if profile["id"] == payload["profile_id"])
            result = {"profile": state["profile"]}
        elif path == "api/recommendations" and request.method == "GET":
            result = recommendations()
        elif path == "api/impressions" and request.method == "POST":
            state["impressions"].append(payload)
            result = {"status": "ok"}
        elif path == "api/demo/snapshot" and request.method == "POST":
            if payload["action"] == "price_change":
                state["version"] = 2
            elif payload["action"] == "source_down":
                state["down"] = True
            else:
                state.update(version=1, down=False)
            result = {"status": "ok"}
        elif path == "explanations" and request.method == "POST":
            ref = payload["offer_ref"]
            if state["down"]:
                result = {"status": "unavailable", "remove_offer_ref": ref}
            elif ref.rsplit("-", 1)[-1] != str(state["version"]):
                result = {"status": "changed", "remove_offer_ref": ref}
            else:
                result = {
                    "status": "ok", "text": "Учебное сравнение" if payload["intent"] == "compare" else "Учебное объяснение",
                    "checked_at": STAMP, "fallback": True, "cost": {"amount": "0.0025", "currency": "USD"},
                    "latency_ms": 12, "usage": [{"prompt_tokens": 620, "completion_tokens": 25}],
                }
        else:
            raise AssertionError(f"Unexpected browser request: {request.method} {path}")
        route.fulfill(content_type="application/json", body=json.dumps(result))

    page.route("**/api/**", handle)
    page.route("**/explanations", handle)
    return state


def smoke(browser, base_url, mocked):
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    page.set_default_timeout(4500)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    mock_state = mock_api(page) if mocked else None

    response = page.goto(base_url)
    assert response and response.ok, "The dashboard page must load at /"
    cards = page.get_by_test_id("offer-card")
    expect(cards.first).to_be_visible()
    assert 1 <= cards.count() <= 3, "The storefront must render at most three cards"
    expect(page.get_by_text("Из каталога", exact=True).first).to_be_visible()
    expect(page.get_by_test_id("purchase-item").first).to_be_visible()
    source = page.get_by_test_id("edge-source").first
    expect(source).to_be_visible()
    if mocked:
        expect(source).to_have_attribute("href", f"{base_url}{SOURCE}")
    else:
        source_url = source.get_attribute("href")
        if source_url.startswith(f"{base_url}/evidence/"):
            assert page.request.get(source_url).ok, "The evidence link must resolve"
    expect(page.get_by_test_id("rejection").first).to_be_visible()

    first = cards.first
    first.get_by_role("button", name="Почему?").click()
    expect(page.locator("#explanation-meta")).to_be_visible(timeout=15000)
    expect(page.get_by_test_id("explanation-text")).not_to_be_empty()
    expect(page.get_by_test_id("explanation-cost")).not_to_be_empty()
    if mocked:
        expect(page.get_by_test_id("explanation-text")).to_have_text("Учебное объяснение")
        expect(page.get_by_test_id("explanation-cost")).to_contain_text("0,0025")
        expect(page.get_by_test_id("explanation-usage")).to_contain_text("620 на входе · 25 на выходе")
        assert mock_state["impressions"] == [{
            "decision_id": "mock-decision", "offer_refs": ["mock-offer-0-1", "mock-offer-1-1"],
        }]

    first.get_by_role("button", name="Сравнить").click()
    expect(page.locator("#explanation-meta")).to_be_visible(timeout=15000)
    expect(page.get_by_test_id("explanation-text")).not_to_be_empty()
    if mocked:
        expect(page.get_by_test_id("explanation-text")).to_have_text("Учебное сравнение")

    old_ref = cards.first.get_attribute("data-offer-ref")
    old_name = cards.first.get_by_role("heading").inner_text()
    old_price = cards.first.get_by_test_id("offer-price").inner_text()
    page.get_by_role("button", name="Изменить цену").click()
    expect(page.get_by_test_id("snapshot-notice")).to_be_visible()
    panel = page.locator("#explanation")
    previous_explanation_closed = panel.is_hidden()
    if mocked:
        cards.first.get_by_role("button", name="Почему?").click()
    else:
        held = []

        def delay_stale_response(route):
            if route.request.post_data_json["offer_ref"] == old_ref:
                held.append((route, route.fetch()))
            else:
                route.continue_()

        page.route("**/explanations", delay_stale_response)
        with page.expect_request("**/explanations"):
            cards.first.get_by_role("button", name="Почему?").click()
        cards.nth(1).get_by_role("button", name="Почему?").click()
        expect(page.locator("#explanation-meta")).to_be_visible()
        route, response = held.pop()
        assert response.json()["status"] == "changed"
        route.fulfill(response=response)
        page.unroute("**/explanations", delay_stale_response)
    expect(page.locator(f'[data-offer-ref="{old_ref}"]')).to_have_count(0)
    assert previous_explanation_closed, "A changed snapshot must dismiss the previous explanation"
    if not mocked:
        expect(panel).to_be_visible()
    expect(page.locator("#edge-list li").filter(has_text=old_name).first).to_contain_text("Условия изменились или недоступны")
    expect(page.get_by_test_id("refresh-offers")).to_be_visible()
    page.get_by_test_id("refresh-offers").click()
    expect(cards.first.get_by_test_id("offer-price")).not_to_have_text(old_price)

    picker = page.get_by_test_id("profile-select")
    b2c = picker.locator('option[data-group="B2C"]').first
    picker.select_option(value=b2c.get_attribute("value"))
    expect(page.get_by_test_id("profile-group")).to_have_text("B2C")
    expect(cards.first).to_be_visible()

    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Page scrolls horizontally on a narrow viewport"
    page.get_by_role("button", name="Отключить источник").click()
    expect(page.get_by_test_id("snapshot-notice")).to_contain_text("недоступен")
    cards.first.get_by_role("button", name="Почему?").click()
    expect(page.get_by_test_id("refresh-offers")).to_be_visible()
    page.get_by_test_id("refresh-offers").click()
    expect(page.get_by_test_id("empty-offers")).to_be_visible()
    page.get_by_role("button", name="Сбросить").click()
    expect(cards.first).to_be_visible()

    if mocked:
        page.route("**/api/session", lambda route: route.abort())
        picker.select_option("empty")
        expect(page.get_by_test_id("api-error")).to_be_visible()
        expect(picker).to_have_value("individual")
        page.unroute("**/api/session")
    picker.select_option("empty")
    expect(page.get_by_test_id("empty-offers")).to_be_visible()
    if mocked:
        page.route("**/api/recommendations", lambda route: route.abort())
        picker.select_option("individual")
        expect(page.get_by_test_id("api-error")).to_be_visible()
    assert errors == [], errors
    page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", help="Run against the live local app instead of the fixture API")
    options = parser.parse_args()
    server = None
    base_url = options.base_url
    if not base_url:
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietStaticHandler, directory=ROOT))
        Thread(target=server.serve_forever, daemon=True).start()
        base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            smoke(browser, base_url, mocked=server is not None)
            browser.close()
    finally:
        if server:
            server.shutdown()
            server.server_close()
    print("Browser smoke passed.")


if __name__ == "__main__":
    main()
