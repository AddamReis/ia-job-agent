"""Sonda de site novo: sem Submit, sem aprovação e sem gravar estado."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import src.agents.browser_apply as ba
from src.agents.browser_apply import (
    ApplyObservation,
    BrowserApplyAgent,
    FillDecision,
    PreparedStep,
)
from src.agents.site_probe import run_site_probe
from src.core.config import Settings
from src.core.state import JobStatus
from src.models.domain import JobOpportunity


def test_probe_source_uses_the_exact_https_url() -> None:
    vaga = JobOpportunity(
        source="probe",
        external_apply_url="https://ats-nunca-visto.example.com/apply",
    )

    assert (
        BrowserApplyAgent.job_url(vaga)
        == "https://ats-nunca-visto.example.com/apply"
    )


def test_probe_source_rejects_non_https_url() -> None:
    vaga = JobOpportunity(source="probe", external_apply_url="http://inseguro.example")

    with pytest.raises(ba.ValidationError):
        BrowserApplyAgent.job_url(vaga)


def test_submit_cta_is_never_treated_as_landing_apply_button() -> None:
    assert BrowserApplyAgent._is_submit_label("Submit Application") is True
    assert BrowserApplyAgent._is_submit_label("Enviar candidatura") is True
    assert BrowserApplyAgent._is_submit_label("Apply to this job") is False
    assert BrowserApplyAgent._is_apply_cta_label("Submit Application") is False


class _Repo:
    def __init__(self) -> None:
        self.writes = 0

    def update_job(self, *_args, **_kwargs) -> None:
        self.writes += 1

    def create_approval(self, *_args, **_kwargs) -> None:
        self.writes += 1

    def get_company_by_name(self, _name: str) -> None:
        return None


class _Patterns:
    def __init__(self) -> None:
        self.writes = 0

    def suggest(self, *_args, **_kwargs) -> dict[str, Any]:
        return {}

    def suggest_action(self, *_args, **_kwargs) -> dict[str, Any]:
        return {}

    def record(self, *_args, **_kwargs) -> None:
        self.writes += 1

    def record_action(self, *_args, **_kwargs) -> None:
        self.writes += 1


class _Browser:
    def __init__(self) -> None:
        self.closed = []

    def close_tab(self, page) -> None:
        self.closed.append(page)


def test_probe_reads_fields_without_submit_or_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://ats-novo.example.com/apply"
    snapshot = {
        "url": url,
        "title": "Apply",
        "fields": [
            {
                "index": 0,
                "label": "Full name",
                "options": [],
            }
        ],
    }
    decisao = FillDecision(
        index=0,
        signature="name",
        selector="data-agent-field=0",
        kind="text",
        value="Addam",
        source="profile",
        required=True,
    )
    steps = [PreparedStep(1, url, "ats-novo.example.com", [decisao], "Continue")]
    vistos: dict[str, Any] = {}

    def falso_open(job: JobOpportunity):
        return "pagina", dict(snapshot), ApplyObservation(False, "portal_externo")

    def falso_walk(
        page, job, *, on_step=None, allow_submit=False, skip_resume_check=False
    ):
        vistos["allow_submit"] = allow_submit
        vistos["skip_resume_check"] = skip_resume_check
        if on_step is not None:
            on_step(steps[0], page, snapshot)
        return steps

    monkeypatch.setattr(ba, "snapshot_form", lambda _page: dict(snapshot))
    monkeypatch.setattr(ba, "visible_buttons", lambda _page: [{"text": "Continue"}])

    marcador_desafios = object()
    agent = object.__new__(BrowserApplyAgent)
    agent.repo = _Repo()
    agent.patterns = _Patterns()
    agent.browser = _Browser()
    agent.challenges = marcador_desafios
    agent.settings = Settings()
    agent._pending_ui_actions = []
    agent._open = falso_open
    agent._walk_steps = falso_walk

    relatorio = agent.probe(
        JobOpportunity(
            source="probe",
            external_apply_url=url,
            company="ATS Novo",
            title="Vaga nova",
            status=JobStatus.QUALIFIED,
        ),
        knowledge={"route": "external_signup", "known_portal": False},
    )

    assert vistos["allow_submit"] is False
    assert vistos["skip_resume_check"] is True
    assert relatorio["status"] == "ok"
    assert relatorio["submit"] == {"attempted": False, "confirmation": "not_attempted"}
    assert relatorio["fields"][0]["source"] == "profile"
    assert relatorio["fields"][0]["label"] == "Full name"
    assert relatorio["learned_sources"] == []
    assert agent.repo.writes == 0
    assert agent.patterns.writes == 0
    assert agent.challenges is marcador_desafios
    assert len(agent.browser.closed) == 1


def test_probe_turns_human_gate_into_report_instead_of_guessing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.core.errors import HumanActionRequired

    url = "https://ats-novo.example.com/apply"
    monkeypatch.setattr(
        ba, "snapshot_form", lambda _page: {"url": url, "title": "Apply", "fields": []}
    )
    monkeypatch.setattr(ba, "visible_buttons", lambda _page: [])

    agent = object.__new__(BrowserApplyAgent)
    agent.repo = _Repo()
    agent.patterns = _Patterns()
    agent.browser = _Browser()
    agent.challenges = None
    agent.settings = Settings()
    agent._pending_ui_actions = []
    agent._open = lambda job: ("pagina", {}, ApplyObservation(False, "portal_externo"))

    def bloqueia(*_args, **_kwargs):
        raise HumanActionRequired("autorização de trabalho", "sem evidência humana")

    agent._walk_steps = bloqueia

    relatorio = agent.probe(
        JobOpportunity(source="probe", external_apply_url=url),
        knowledge={"route": "external_signup"},
    )

    assert relatorio["status"] == "needs_human"
    assert "autorização de trabalho" in relatorio["details"]
    assert relatorio["submit"]["attempted"] is False
    assert agent.repo.writes == 0


def test_run_site_probe_marks_a_never_seen_domain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    capturado: dict[str, Any] = {}

    class Agente:
        repo = _Repo()

        def probe(self, job, *, knowledge=None, patterns=None):
            capturado["knowledge"] = dict(knowledge or {})
            capturado["patterns"] = patterns
            return {"status": "ok", "fields": [], "submit": {"attempted": False}}

    relatorio = run_site_probe(
        Agente(),  # type: ignore[arg-type]
        Settings(),
        "https://domain-nunca-visto.example.com/apply",
        company="Empresa Nova",
    )

    assert relatorio["novel_site"] is True
    assert relatorio["known_portal"] is False
    assert relatorio["learned_route"] is False
    assert relatorio["memory_isolated"] is True
    assert capturado["knowledge"]["route"] == "external_signup"
    assert capturado["patterns"] is not None
    assert not Path(capturado["patterns"].path).exists()
