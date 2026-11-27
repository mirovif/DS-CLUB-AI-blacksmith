"""Synthetic replay of approved catalog links, enabled only for the review demo."""

from datetime import date

from softline_candidates import Rule
from softline_candidates.rules import WINDOWS_KASPERSKY_RULE


REVIEW_DATE = date(2026, 11, 27)
REPLAY_TIME = "2026-11-27T00:00:00+03:00"
SNAPSHOT_TIME = "2026-11-26T18:31:00+03:00"
OFFICE = "EP2-06605"
OFFICE_NAME = "Office Home and Business 2024 All Lng Retail Online CE Only ESD"
ENDPOINT = "KL4863RAQFR"
ENDPOINT_NAME = ("Kaspersky Endpoint Security для бизнеса – Стандартный Russian Edition. "
                 "50-99 Node 1 year Renewal License - Лицензия")

OFFICE_OCR = Rule(
    rule_id="office-hb-2024-contentreader-pdf15-ocr",
    anchor_names=(OFFICE_NAME,),
    anchor_skus=(OFFICE,),
    relation_type="dependent_addon",
    fact="На вашем ПК с Windows 11 и Office 2024 ContentReader PDF 15 Business распознаёт текст "
         "в сканах PDF и переносит его в редактируемые документы Word или таблицы Excel.",
    verified_on=REVIEW_DATE,
    source_url="https://contentai.ru/contentreader-pdf/15/office",
    supporting_urls=("https://store.softline.ru/contentai/cr15-2s1w01-324028/",),
    target_vendor="Content AI (ООО «Контент ИИ», ранее ABBYY Россия)",
    target_name="ContentReader PDF 15 Business (лицензия Standalone на 1 год), Электронная лицензия, 1 ПК",
    target_group_id="205525",
    requirements={
        "installed_os": ("Windows 11",),
        "architecture": ("x64",),
        "office_desktop": ("Office Home and Business 2024",),
        "task": ("ocr_scans_for_word_excel",),
        "workstations": ("1",),
        "contentreader_requirements_met": ("yes",),
    },
    offer_requirements={
        "vendor_code": ("CR15-2S1W01",),
        "Платформа": ("Windows",),
        "Тип лицензии": ("Подписка",),
        "Тип организации": ("Коммерческая",),
        "Срок действия": ("12 мес.",),
    },
)

ENDPOINT_MAIL = Rule(
    rule_id="endpoint-standard-mail-gateway-10-addresses",
    anchor_names=(ENDPOINT_NAME,),
    anchor_skus=(ENDPOINT,),
    relation_type="dependent_addon",
    fact="При действующей защите рабочих мест и вашем отдельном корпоративном SMTP-шлюзе "
         "Kaspersky Secure Mail Gateway проверяет входящую почту на вредоносные вложения. "
         "Базовая лицензия нужна на ваши 10 почтовых адресов. Цена на карточке указана за один адрес.",
    verified_on=REVIEW_DATE,
    source_url="https://regulhub.kaspersky.ru/upload/iblock/808/yskj060wxi29zh1np5pmuqr0jbaqphjr.pdf",
    supporting_urls=("https://www.kaspersky.ru/small-to-medium-business-security/downloads/endpoint",
                     "https://store.softline.ru/kaspersky/kl4313rakfs-3846/"),
    target_vendor="«Лаборатория Касперского»",
    target_name="Kaspersky Security для почтовых серверов базовая лицензия на 1 год по количеству почтовых адресов",
    target_group_id="3707",
    requirements={
        "active_endpoint": ("yes",),
        "task": ("scan_inbound_mail_at_gateway",),
        "mail_topology": ("on_prem_smtp_gateway",),
        "ksmg_release": ("3.1.0.9599",),
        "gateway_environment": ("VMware ESXi",),
        "ksmg_requirements_met": ("yes",),
        "mail_addresses": ("10",),
        "has_mail_security_license": ("no",),
    },
    offer_requirements={
        "vendor_code": ("KL4313RAKFS",),
        "Тип лицензии": ("Полная версия",),
        "Пользователь": ("Юрлицо",),
        "Тип организации": ("Коммерческая",),
        "Срок действия": ("12 мес.",),
    },
)
EXTENSIONS = (OFFICE_OCR, ENDPOINT_MAIL)



def review_profile(key, name, rule, attributes, *, group="B2B", buyer="legal_entity",
                   organization="коммерческая"):
    anchor = rule.anchor_skus[0]
    return {
        "id": key, "name": name, "group": group, "organization_type": buyer,
        "buyer_organization": organization,
        "purchases": [{"item_id": anchor, "sku": anchor, "name": rule.anchor_names[0], **attributes}],
    }


def review_offer(offer_id, sku, amount, rule, params):
    return {
        "offer_id": offer_id, "name": rule.target_name, "sku": sku,
        "vendor": rule.target_vendor, "group_id": rule.target_group_id,
        "available": True, "amount": amount, "currency": "RUR",
        "organization_types": [], "catalog_params": params,
        "checked_at": SNAPSHOT_TIME, "version": "catalog-review",
    }


def extend_fixture(fixture):
    office = {"installed_os": "Windows 11", "architecture": "x64", "office_desktop": "Office Home and Business 2024",
              "task": "ocr_scans_for_word_excel", "workstations": "1", "contentreader_requirements_met": "yes"}
    mail = {"active_endpoint": "yes", "task": "scan_inbound_mail_at_gateway", "mail_topology": "on_prem_smtp_gateway",
            "ksmg_release": "3.1.0.9599", "gateway_environment": "VMware ESXi", "ksmg_requirements_met": "yes",
            "mail_addresses": "10", "has_mail_security_license": "no"}
    unknown_gateway = {key: value for key, value in mail.items() if key != "ksmg_requirements_met"}
    windows = {"installed_os": "Windows 11 Pro", "windows_release": "25H2", "architecture": "x64",
               "device_count": "3", "system_requirements_met": "yes", "my_kaspersky_and_internet": "yes"}
    return fixture | {
        "catalog_as_of": REPLAY_TIME,
        "profiles": [*fixture["profiles"],
            review_profile("ocr-ok", "Office 2024 · Windows · OCR сканов", OFFICE_OCR, office),
            review_profile("ocr-mac", "Office 2024 · macOS · OCR сканов", OFFICE_OCR,
                           office | {"installed_os": "macOS"}),
            review_profile("ocr-government", "Office 2024 · госорганизация", OFFICE_OCR, office,
                           organization="государственная"),
            review_profile("mail-ok", "Endpoint · SMTP-шлюз · 10 адресов", ENDPOINT_MAIL, mail),
            review_profile("mail-unknown", "Endpoint · параметры шлюза неизвестны", ENDPOINT_MAIL, unknown_gateway),
            review_profile("mail-personal", "Endpoint · физлицо", ENDPOINT_MAIL, mail,
                           group="B2C", buyer="individual", organization="для дома"),
            review_profile("windows-control", "Windows 11 Pro · домашний профиль", WINDOWS_KASPERSKY_RULE,
                           windows, group="B2C", buyer="individual", organization="для дома"),
        ],
        "offers": [*fixture["offers"],
            review_offer("324028", "CR15-2S1W01", 16800, OFFICE_OCR, {
                "Платформа": ("Windows",), "Тип лицензии": ("Подписка",), "Тип организации": ("Коммерческая",),
                "Срок действия": ("12 мес.",), "Пользователь": ("не определено",),
            }),
            review_offer("3846", "KL4313RAKFS", 2496.33, ENDPOINT_MAIL, {
                "Тип лицензии": ("Полная версия",), "Пользователь": ("Юрлицо",), "Тип организации": ("Коммерческая",),
                "Срок действия": ("12 мес.",), "Единица цены": ("address",),
            }),
            review_offer("416861", "KL1041ROCFS", 2786.45, WINDOWS_KASPERSKY_RULE, {
                "Платформа": ("Windows 11",), "Тип лицензии": ("Полная версия",), "Пользователь": ("Физлицо",),
                "Тип организации": ("Для дома",), "Срок действия": ("12 мес.",),
            }),
        ],
    }
