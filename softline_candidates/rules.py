"""Reviewed directed rules for catalog complements."""
from datetime import date

from . import Rule

CSP_WORKSTATION_NAMES = (
    "Лицензия на право использования СКЗИ КриптоПро CSP версии 5.0 на одном рабочем месте",
    "Лицензия на право использования СКЗИ КриптоПро CSP версии 5.0 на одном рабочем месте (годовая)",
)
RUTOKEN_FAMILY = "https://www.rutoken.ru/products/all/rutoken-ecp-3/"
RUTOKEN_SETUP = "https://dev.rutoken.ru/pages/viewpage.action?pageId=124125206"

RUTOKEN_RULES = tuple(
    Rule(
        rule_id=f"csp-workstation-rutoken-slim-{connector[-1].lower()}-{certification.lower()}",
        anchor_names=CSP_WORKSTATION_NAMES,
        target_vendor="Актив",
        target_name=f"Актив Рутокен ЭЦП 3.0 3100, версия NFC Slim-{connector[-1]}, сертификат {certification}",
        relation_type="dependent_addon",
        requirements={
            "csp_release": ("5.0 R2", "5.0 R3"), "platform": ("Windows",),
            "signature_key_mode": ("non_exportable",), "usb_connector": (connector,),
            "token_certification": (certification,),
        },
        fact=f"Рутокен ЭЦП 3.0 NFC Slim-{connector[-1]} подключается через {connector}. "
             "В связке с КриптоПро CSP 5.0 R2/R3 на Windows его можно использовать для электронной "
             "подписи с неизвлекаемым ключом при настройке по инструкции производителя.",
        source_url=RUTOKEN_FAMILY,
        supporting_urls=(RUTOKEN_SETUP,),
        verified_on=date(2026, 11, 26),
    )
    for connector in ("USB-A", "USB-C")
    for certification in ("ФСБ", "ФСТЭК")
)


WINDOWS_SKU = "FQC-10572"
WINDOWS_NAME = "Win Pro 11 64-bit All Lng PK Lic Online DwnLd NR"
KASPERSKY_FAMILY = "https://store.softline.ru/kaspersky/kaspersky-standard/"
KASPERSKY_CARD = "https://store.softline.ru/kaspersky/kl1041rocfs-416861/"

WINDOWS_KASPERSKY_RULE = Rule(
    rule_id="windows-11-pro-kaspersky-standard-home-3",
    anchor_names=(WINDOWS_NAME,),
    anchor_skus=(WINDOWS_SKU,),
    relation_type="dependent_addon",
    fact="Kaspersky Standard защищает ПК под Windows 11 Pro. Базовая годовая лицензия "
         "на три устройства подходит для домашнего профиля с тремя совместимыми ПК.",
    source_url="https://www.kaspersky.ru/standard",
    supporting_urls=(KASPERSKY_FAMILY, KASPERSKY_CARD,
                     "https://support.kaspersky.ru/help/Kaspersky/Win21.26/it-IT/43520.htm"),
    verified_on=date(2026, 11, 26),
    target_vendor="«Лаборатория Касперского»",
    target_group_id="341252",
    target_name="Kaspersky Standard лицензия Base Card Russian Edition на 1 год и на 3 устройства",
    requirements={
        "installed_os": ("Windows 11 Pro",),
        "windows_release": ("24H2", "25H2"),
        "architecture": ("x64",),
        "device_count": ("3",),
        "system_requirements_met": ("yes",),
        "my_kaspersky_and_internet": ("yes",),
    },
    offer_requirements={
        # The seller's public product family documents these as base licenses for three devices.
        "vendor_code": ("KL1041ROCFS", "KL1041RDCFS", "KL1041RBCFS"),
        "Платформа": ("Windows 11", "Windows 11 Pro"),
        "Тип лицензии": ("Полная версия",),
        "Срок действия": ("12 мес.",),
        "Пользователь": ("Физлицо",),
        "Тип организации": ("Для дома",),
    },
)

CATALOG_RULES = (*RUTOKEN_RULES, WINDOWS_KASPERSKY_RULE)
