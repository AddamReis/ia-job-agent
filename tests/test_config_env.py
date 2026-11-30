"""Overrides de configuração necessários para o deploy no DGX Spark."""
from __future__ import annotations

from pathlib import Path

from src.core.config import Settings


def test_browser_source_can_be_overridden_for_dgx(tmp_path: Path, monkeypatch) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        "browser:\n  source: chrome\n", encoding="utf-8"
    )
    monkeypatch.setenv("AI_JOB_BROWSER_SOURCE", "")

    settings = Settings.load(tmp_path)

    assert settings.browser.source == ""


def test_config_dir_can_be_overridden_for_smoke_runs(
    tmp_path: Path, monkeypatch
) -> None:
    config_dir = tmp_path / "smoke" / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "config.yaml").write_text("app:\n  name: Smoke\n", encoding="utf-8")
    monkeypatch.setenv("AI_JOB_CONFIG_DIR", str(tmp_path / "smoke"))
    monkeypatch.delenv("AI_JOB_BROWSER_SOURCE", raising=False)

    settings = Settings.load()

    assert settings.app.name == "Smoke"


def test_load_falls_back_to_working_directory(tmp_path: Path, monkeypatch) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text("app:\n  name: DGX\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AI_JOB_BROWSER_SOURCE", raising=False)

    settings = Settings.load(tmp_path / "site-packages")

    assert settings.app.name == "DGX"


def test_browser_source_defaults_to_config_when_env_is_absent(
    tmp_path: Path, monkeypatch
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        "browser:\n  source: chrome\n", encoding="utf-8"
    )
    monkeypatch.delenv("AI_JOB_BROWSER_SOURCE", raising=False)

    settings = Settings.load(tmp_path)

    assert settings.browser.source == "chrome"


def test_cdp_url_can_be_overridden_for_apply_container(
    tmp_path: Path, monkeypatch
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        'browser:\n  cdp_url: "http://127.0.0.1:9222"\n', encoding="utf-8"
    )
    monkeypatch.setenv("AI_JOB_CDP_URL", "http://browser:9222")

    settings = Settings.load(tmp_path)

    assert settings.browser.cdp_url == "http://browser:9222"


def test_cdp_url_defaults_to_config_when_env_is_absent(
    tmp_path: Path, monkeypatch
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        'browser:\n  cdp_url: "http://127.0.0.1:9222"\n', encoding="utf-8"
    )
    monkeypatch.delenv("AI_JOB_CDP_URL", raising=False)

    settings = Settings.load(tmp_path)

    assert settings.browser.cdp_url == "http://127.0.0.1:9222"


def test_cv_path_can_be_overridden_for_container(tmp_path: Path, monkeypatch) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        'profile:\n  cv_path: "C:\\\\Users\\\\addam\\\\Downloads\\\\cv.pdf"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("AI_JOB_CV_PATH", "/app/data/cv/cv-internacional.pdf")

    settings = Settings.load(tmp_path)

    assert settings.profile.cv_path == "/app/data/cv/cv-internacional.pdf"
