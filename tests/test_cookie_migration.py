"""Migração de cookies por CDP, sem copiar perfil cifrado do Windows."""
from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest

import src.execution.web.linkedin_logged as logged


def _fake_playwright(contextos: list[Any]) -> tuple[dict[str, Any], Any]:
    capturado: dict[str, Any] = {}

    class Contexto:
        def cookies(self) -> list[dict[str, Any]]:
            return contextos[0]

        def add_cookies(self, cookies: list[dict[str, Any]]) -> None:
            capturado["cookies"] = cookies

    class Navegador:
        contexts = [Contexto()]

    class Chromium:
        def connect_over_cdp(self, url: str, timeout: int = 30000) -> Navegador:
            capturado["url"] = url
            capturado["timeout"] = timeout
            return Navegador()

    class Driver:
        chromium = Chromium()

    class Gerenciador:
        def start(self) -> Driver:
            return Driver()

    modulo = SimpleNamespace(sync_playwright=lambda: Gerenciador())
    return capturado, modulo


def test_export_cookies_returns_only_real_cookies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    originais = [
        {
            "name": "li_at",
            "value": "valor-secreto",
            "domain": ".linkedin.com",
            "path": "/",
            "expires": 1893456000,
            "httpOnly": True,
            "secure": True,
            "sameSite": "Lax",
        },
        {"name": "incompleto", "value": "x"},
    ]
    _capturado, modulo = _fake_playwright([originais])
    monkeypatch.setitem(sys.modules, "playwright.sync_api", modulo)

    cookies = logged.export_cookies("http://127.0.0.1:9222", 5000)

    assert len(cookies) == 1
    assert cookies[0]["name"] == "li_at"
    assert cookies[0]["value"] == "valor-secreto"
    assert "incompleto" not in str(cookies)


def test_import_cookies_normalizes_domain_path_and_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capturado, modulo = _fake_playwright([[]])
    monkeypatch.setitem(sys.modules, "playwright.sync_api", modulo)

    total = logged.import_cookies(
        "http://browser:9222",
        [
            {
                "name": "li_at",
                "value": "valor-secreto",
                "domain": ".linkedin.com",
                "path": "",
                "expires": "1893456000.0",
                "httpOnly": True,
                "secure": True,
                "sameSite": "Lax",
            },
            {"name": "sem-dominio", "value": "x"},
        ],
        5000,
    )

    assert total == 1
    assert capturado["url"] == "http://browser:9222"
    assert capturado["timeout"] == 5000
    assert capturado["cookies"][0]["domain"] == "linkedin.com"
    assert capturado["cookies"][0]["path"] == "/"
    assert capturado["cookies"][0]["expires"] == 1893456000


def test_import_cookies_rejects_empty_file(monkeypatch: pytest.MonkeyPatch) -> None:
    _capturado, modulo = _fake_playwright([[]])
    monkeypatch.setitem(sys.modules, "playwright.sync_api", modulo)

    with pytest.raises(logged.LoggedBrowserUnavailable):
        logged.import_cookies("http://browser:9222", [])
