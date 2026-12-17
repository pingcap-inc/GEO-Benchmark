"""DataForSEO credentials shared by prompt research and the ChatGPT consumer provider."""

from __future__ import annotations

import base64
import os

DATAFORSEO_ENV_VARS = ("DATAFORSEO_LOGIN", "DATAFORSEO_PASSWORD")


class DataForSEOCredentialsError(RuntimeError):
    pass


def dataforseo_credentials() -> tuple[str, str] | None:
    login = os.getenv("DATAFORSEO_LOGIN")
    password = os.getenv("DATAFORSEO_PASSWORD")
    return (login, password) if login and password else None


def dataforseo_auth_header() -> str:
    credentials = dataforseo_credentials()
    if not credentials:
        raise DataForSEOCredentialsError("Missing DataForSEO credentials (DATAFORSEO_LOGIN, DATAFORSEO_PASSWORD).")
    return "Basic " + base64.b64encode(f"{credentials[0]}:{credentials[1]}".encode()).decode()
