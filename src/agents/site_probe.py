"""Prova de capacidade em portal nunca visto, sem Submit e sem gravar estado.

O comando ``site-probe`` usa o mesmo ``BrowserApplyAgent`` da candidatura real:
abre a URL, segue CTAs de landing, lê o formulário renderizado e pede ao
resolvedor (regras locais + DGX) a decisão de cada campo. A diferença é que a
sonda não cria aprovação, não muda status de vaga, não faz upload de CV, não
tenta CAPTCHA/MFA e nunca clica em Submit.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from ..core.config import Settings
from ..core.state import JobStatus
from ..execution.web.site_patterns import SitePatternStore, domain_of
from ..models.domain import JobOpportunity
from .application_worker import portal_knowledge
from .browser_apply import BrowserApplyAgent


def _empresa_conhecida(agent: BrowserApplyAgent, nome: str) -> Any | None:
    getter = getattr(agent.repo, "get_company_by_name", None)
    if not callable(getter):
        return None
    try:
        return getter(nome)
    except Exception:
        return None


def run_site_probe(
    agent: BrowserApplyAgent,
    settings: Settings,
    url: str,
    *,
    company: str = "",
    title: str = "",
    isolate_memory: bool = True,
) -> dict[str, Any]:
    """Executa a sonda e devolve um relatório auditável, sem valores pessoais."""
    dominio = domain_of(url)
    vaga = JobOpportunity(
        id=f"probe-{uuid4().hex[:12]}",
        source="probe",
        company=company or dominio,
        title=title or "Site probe",
        status=JobStatus.QUALIFIED,
        url=url,
        external_apply_url=url,
        description=(
            f"Sonda de leitura em {url}. Não é vaga candidatável; apenas observa "
            "o formulário e as decisões necessárias."
        ),
    )
    padroes_reais = SitePatternStore(settings.resolve("data/site_patterns.json"))
    conhecimento = portal_knowledge(
        vaga, _empresa_conhecida(agent, vaga.company), settings, padroes_reais
    )

    temporario: TemporaryDirectory[str] | None = None
    padroes_isolados: SitePatternStore | None = None
    if isolate_memory:
        temporario = TemporaryDirectory(prefix="site-probe-")
        padroes_isolados = SitePatternStore(Path(temporario.name) / "site_patterns.json")
    try:
        relatorio = agent.probe(
            vaga, knowledge=conhecimento, patterns=padroes_isolados
        )
    finally:
        if temporario is not None:
            temporario.cleanup()

    relatorio.update(
        {
            "probe_id": vaga.id,
            "probed_at": datetime.now(timezone.utc).isoformat(),
            "company": vaga.company,
            "probe_title": vaga.title,
            "memory_isolated": isolate_memory,
            "novel_site": not conhecimento.get("known_portal", False)
            and not conhecimento.get("learned_route", False),
            "known_portal": bool(conhecimento.get("known_portal", False)),
            "learned_route": bool(conhecimento.get("learned_route", False)),
            "trusted_portal": bool(conhecimento.get("trusted_portal", False)),
            "has_account": bool(conhecimento.get("has_account", False)),
        }
    )
    return relatorio
