"""Verify the optional catalog review with Chromium and the real Why route."""

import argparse
from decimal import Decimal
import json
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from browser_smoke import set_scenario

CASES = (
    ("ocr-mac", "324028", "incompatible", "Товар несовместим с покупкой"),
    ("ocr-government", "324028", "wrong_organization_type", "Для другого типа клиента"),
    ("mail-unknown", "3846", "unknown_compatibility", "Совместимость не подтверждена"),
    ("mail-personal", "3846", "wrong_client_type", "Для другого типа клиента"),
    ("ocr-ok", "324028", "CR15-2S1W01", "документы Word или таблицы Excel"),
    ("mail-ok", "3846", "KL4313RAKFS", "10 почтовых адресов"),
    ("windows-control", "416861", "KL1041ROCFS", "тремя совместимыми ПК"),
)


def endpoint(path):
    return lambda response: urlsplit(response.url).path == path


def verify(browser, base_url, case):
    profile_id, offer_id, expected, text = case
    with browser.new_context(viewport={"width": 1440, "height": 1000}) as context:
        page = context.new_page()
        page.set_default_timeout(7000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        with page.expect_response(endpoint("/api/recommendations")):
            page.goto(base_url)
        with page.expect_response(endpoint("/api/recommendations")) as displayed:
            set_scenario(page, profile_id, "reset")
        decision = displayed.value.json()
        assert displayed.value.ok and decision["profile"]["id"] == profile_id
        page.get_by_role("link", name="Рекомендации", exact=True).click()
        main = page.get_by_role("main")
        if expected in {"incompatible", "wrong_organization_type", "unknown_compatibility", "wrong_client_type"}:
            assert not decision["cards"]
            assert [(record["offer_id"], record["reason_code"]) for record in decision["rejected"]] == [
                (offer_id, expected),
            ]
            main.get_by_text("Граф связей и причины исключений").click()
            expect(main.locator(".graph").get_by_text(text)).to_be_visible()
            assert not errors, errors
            print(json.dumps({"profile": profile_id, "offer_id": offer_id, "rejected": expected},
                             ensure_ascii=False), flush=True)
            return

        card, = decision["cards"]
        assert (card["offer_id"], card["sku"], card["item_id"], card["available"]) == (offer_id, expected, None, True)
        selected = main.locator(f'[data-offer-ref="{card["offer_ref"]}"]')
        expect(selected.get_by_role("heading", name=card["name"])).to_be_visible()
        price_text = selected.locator(".price").inner_text()
        if offer_id == "3846":
            assert Decimal(str(card["amount"])) == Decimal("2496.33") and card["amount_unit"] == "address"
            assert "за адрес" in price_text
        with page.expect_response(endpoint("/explanations"), timeout=160000) as answered:
            selected.get_by_role("button", name="Почему?").click()
        response = answered.value
        reply = response.json()
        assert response.ok and response.request.post_data_json == {"offer_ref": card["offer_ref"], "intent": "why"}
        print(json.dumps({"profile": profile_id, "offer_id": offer_id, "sku": expected, "price": price_text,
                          "checked_at": card["checked_at"], **reply}, ensure_ascii=False), flush=True)
        assert reply["status"] == "ok" and reply["model_status"] == "ok" and not reply["fallback"]
        assert reply["evidence_ids"] == [f'{offer_id}:{card["version"]}']
        assert [(event["name"], event["offer_id"], event["status"]) for event in reply["tool_trace"]] == [
            ("check_offer", offer_id, "ok"), ("get_offer_evidence", offer_id, "ok"),
        ]
        assert text in reply["text"]
        assistant = page.get_by_role("dialog", name="Помощник Softline")
        expect(assistant.locator(".bubble > p").filter(has_text=text)).to_be_visible()
        expect(assistant.locator(".bubble small").last).to_contain_text("Ответ агента")
        if offer_id == "3846":
            assert "2496.33 RUB за адрес" in reply["text"]
            assert reply["tool_trace"][0]["amount_unit"] == "address"
            expect(assistant.locator(".bubble > p").filter(has_text="2496.33 RUB за адрес")).to_be_visible()
        assert not errors, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            for case in CASES:
                verify(browser, args.base_url, case)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
