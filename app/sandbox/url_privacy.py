"""Общее правило для сервиса и отдельного процесса llms-gen."""

import re
from html import unescape
from urllib.parse import parse_qsl, urlsplit

PRIVATE_URL_MESSAGE = "В ссылке есть данные доступа. Укажите публичный адрес сайта без них."
PRIVATE_URL_EXIT = 78
_PRIVATE_NAMES = {
    "token", "key", "secret", "password", "passwd", "signature", "sig", "apikey",
    "api_key", "access_key", "client_secret", "auth", "authorization", "jwt",
    "preview_nonce", "nonce", "x_amz_credential", "x_amz_signature", "x_goog_signature",
}


def private_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return True
    if parts.username is not None or parts.password is not None:
        return True
    fragment_params = parts.fragment.split("?", 1)[-1]
    for params in (parts.query, fragment_params):
        for name, value in parse_qsl(params):
            name = name.casefold().replace("-", "_")
            if value and (name in _PRIVATE_NAMES or name.endswith(("_token", "_secret", "_password"))):
                return True
    return False


def contains_private_link(text: str) -> bool:
    # Проверяем также ссылки внутри текста страниц, которые могли не участвовать в обходе.
    return any(private_url(link.group()) for link in re.finditer(r"""(?:https?://|/|[?#])[^\s<>"']+""", unescape(text)))
