"""Reviewed directed rules for the initial catalog family."""
from datetime import date

from . import Rule

CSP_WORKSTATION_NAMES = (
    "Лицензия на право использования СКЗИ КриптоПро CSP версии 5.0 на одном рабочем месте",
    "Лицензия на право использования СКЗИ КриптоПро CSP версии 5.0 на одном рабочем месте (годовая)",
)
RUTOKEN_FAMILY = "https://www.rutoken.ru/products/all/rutoken-ecp-3/"
RUTOKEN_SETUP = "https://dev.rutoken.ru/pages/viewpage.action?pageId=124125206"

CATALOG_RULES = tuple(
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
