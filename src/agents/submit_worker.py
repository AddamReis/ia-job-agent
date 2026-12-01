"""Consumidor do check aprovado na PWA — autoriza o envio no Chrome logado.

O operador decide na plataforma intermediária; este worker apenas consome o
aviso persistido pelo check e chama ``BrowserApplyAgent.submit``. Antes disso
ele repete as revalidações determinísticas (remoto, moeda, recência, score e
decisão de classificação). Se a plataforma pedir CAPTCHA/MFA/verificação, o
``submit`` lança ``BlockedByPlatformError`` e o evento é encerrado como FAILED:
não há retry automático nem tentativa de burla.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..core.config import Settings
from ..core.events import EventBus
from ..core.logging import log_event
from ..core.errors import BlockedByPlatformError, HumanActionRequired, JobUnavailable
from ..core.state import JobStatus
from ..models.domain import ApprovalRequest, JobOpportunity
from ..storage.database import Repository
from .browser_apply import BrowserApplyAgent
from .qualification import (
    currency_rejection_reason,
    detect_currencies,
    explicit_currency_codes,
    expire_stale_jobs,
    is_remote_location,
    stale_reason,
)

CONSUMER = "apply_submit"
EVENT_TYPE = "review.approved"
PAUSE_FILE_ENV = "AI_JOB_AUTO_APPROVE_PAUSE_FILE"
PAUSE_FILE_DEFAULT = "data/auto_approve_pause.json"


def submit_preflight(
    job: JobOpportunity,
    approval: ApprovalRequest,
    settings: Settings,
    repo: Repository,
) -> str | None:
    """Revalidações determinísticas feitas novamente no processo de envio."""
    if approval.status != "APPROVED":
        return "aprovação não está APPROVED"
    # QUALIFIED entra quando o operador autoriza direto pela PWA: o próprio
    # submit() prepara o formulário e envia, sem etapa anterior de approve.
    if job.status not in {
        JobStatus.QUALIFIED,
        JobStatus.PENDING_APPROVAL,
        JobStatus.APPLYING,
    }:
        return f"vaga em status {job.status.value}; esperava QUALIFIED/PENDING_APPROVAL"
    if repo.has_application_for(job.id):
        return "já existe candidatura registrada"

    stale = stale_reason(job, settings)
    if stale:
        return f"fora da janela de recência: {stale}"
    if job.analysis is not None and job.analysis.is_remote is False:
        return "a vaga deixou de ser 100% remota"
    if settings.search.remote_only and not is_remote_location(
        job.location_normalized or job.location,
        job.title,
        job.description or "",
    ):
        return "remoto não confirmado na revalidação"

    permitidas = {str(item).upper() for item in settings.search.currencies}
    texto = " ".join(
        filter(
            None,
            [job.salary_raw, job.salary_text, job.description or "", job.currency_signal],
        )
    )
    codigos = detect_currencies(texto) | explicit_currency_codes(job.currency, job.currency_signal)
    motivo_moeda = currency_rejection_reason(codigos, permitidas)
    if motivo_moeda:
        return motivo_moeda

    if (job.score or 0) < settings.qualification.min_score:
        return "score abaixo do mínimo na revalidação"
    qualification = job.qualification
    if qualification is not None and qualification.decision != "APPLY":
        return "classificação atual não é APPLY"
    return None


class SubmitWorker:
    """Envia somente vagas cujo check foi aprovado na PWA."""

    def __init__(
        self,
        repo: Repository,
        settings: Settings,
        apply_agent: BrowserApplyAgent,
        bus: EventBus | None = None,
    ) -> None:
        self.repo = repo
        self.settings = settings
        self.apply_agent = apply_agent
        self.bus = bus
        # Circuit breaker do autoenvio: uma barreira de sessão (login/CAPTCHA)
        # pausa novas aprovações automáticas para não drenar a fila QUALIFIED
        # enquanto o navegador não estiver realmente autenticado. O estado fica
        # em disco para sobreviver a restart/redeploy do container.
        caminho = os.getenv(PAUSE_FILE_ENV) or settings.resolve(PAUSE_FILE_DEFAULT)
        self._pause_path = Path(caminho)
        self._auto_pause_until: datetime | None = None
        self._auto_pause_reason = ""
        self._load_pause_state()

    def _load_pause_state(self) -> None:
        """Recupera a pausa persistida; expirada é descartada."""
        try:
            conteudo = self._pause_path.read_text(encoding="utf-8")
        except OSError:
            # Arquivo ausente não apaga uma pausa recém-criada em memória.
            return
        try:
            dados = json.loads(conteudo)
            ate = datetime.fromisoformat(str(dados["until"]))
        except (ValueError, TypeError, KeyError):
            return
        if ate > datetime.now():
            self._auto_pause_until = ate
            self._auto_pause_reason = str(dados.get("reason", ""))[:500]
        else:
            self._auto_pause_until = None
            self._auto_pause_reason = ""
            try:
                self._pause_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _pause_auto_approval(self, reason: str, minutes: int = 30) -> None:
        self._auto_pause_until = datetime.now() + timedelta(minutes=minutes)
        self._auto_pause_reason = reason
        try:
            self._pause_path.parent.mkdir(parents=True, exist_ok=True)
            self._pause_path.write_text(
                json.dumps(
                    {
                        "until": self._auto_pause_until.isoformat(),
                        "reason": reason[:500],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError as exc:
            log_event(
                "submit_worker_auto_approve_pause_persist_failed",
                error=str(exc)[:200],
            )
        log_event(
            "submit_worker_auto_approve_paused",
            reason=reason[:500],
            minutes=minutes,
        )

    def auto_approve(self) -> int:
        """Aprova e enfileira vagas QUALIFIED com score alto, sem clique humano.

        Só publica o evento depois de repetir as mesmas revalidações do envio:
        assim uma vaga fora da janela, com moeda inválida ou classificação que
        deixou de ser APPLY não entra em um laço de FAILED a cada ciclo.
        Aprovação REJECTED (decisão humana explícita) nunca é sobreposta.
        """
        self._load_pause_state()
        if self._auto_pause_until is not None and datetime.now() < self._auto_pause_until:
            return 0
        threshold = int(
            getattr(self.settings.approval, "auto_approve_min_score", 0) or 0
        )
        if threshold <= 0:
            return 0
        # Uma vaga por ciclo: se a sessão estiver inválida, no máximo uma vaga
        # sai de QUALIFIED antes de o circuit breaker pausar novas tentativas.
        limite = 1
        aprovadas = 0
        for job in self.repo.list_jobs(status=JobStatus.QUALIFIED):
            if aprovadas >= limite:
                break
            score = job.score or 0
            if score < threshold:
                continue
            if job.has_applied or self.repo.has_application_for(job.id):
                continue
            if stale_reason(job, self.settings) is not None:
                continue
            approval = self.repo.get_approval_for_job(job.id)
            if approval is not None and approval.status == "REJECTED":
                continue
            if approval is None:
                approval = ApprovalRequest(
                    trace_id=job.trace_id,
                    opportunity_id=job.id,
                    company=job.company,
                    title=job.title,
                    score=job.score,
                    summary=(
                        f"autoaprovação: score {score} >= {threshold}, "
                        "sem pendências humanas conhecidas"
                    ),
                )
                self.repo.create_approval(approval)
            if approval.status != "APPROVED":
                resolvida = self.repo.resolve_approval(approval.id, True)
                approval = resolvida or approval
            bloqueio = submit_preflight(job, approval, self.settings, self.repo)
            if bloqueio:
                log_event(
                    "submit_worker_auto_approve_skipped",
                    job_id=job.id,
                    score=score,
                    reason=bloqueio,
                )
                continue
            self.repo.publish_agent_event(
                CONSUMER, EVENT_TYPE, job.id, {"approval_id": approval.id}
            )
            aprovadas += 1
            log_event(
                "submit_worker_auto_approved",
                job_id=job.id,
                score=score,
                threshold=threshold,
                company=job.company,
            )
        return aprovadas

    def run(self, limit: int | None = None) -> dict[str, int]:
        # A vaga pode envelhecer enquanto esperava o clique na PWA. Antes de
        # consumir o outbox, encerra o que saiu da janela para que a fila e os
        # contadores da PWA deixem de exibi-la como autorizável.
        expire_stale_jobs(self.repo, self.settings)
        # Autoenvio: score alto dispensa o clique; o pré-flight é repetido aqui
        # para não enfileirar vaga inelegível e o envio em si continua passando
        # pelo gate de campos sensíveis/CAPTCHA.
        self.auto_approve()
        eventos = self.repo.claim_agent_events(CONSUMER, limit=max(20, limit or 0))
        counters = {
            "events": len(eventos),
            "submitted": 0,
            "blocked": 0,
            "unavailable": 0,
            "errors": 0,
        }
        log_event("submit_worker_started", events=len(eventos))
        for evento in eventos:
            event_id = str(evento["id"])
            job_id = str(evento.get("job_id") or "")
            payload = evento.get("payload") or {}
            job = self.repo.get_job(job_id) if job_id else None
            approval_id = str(payload.get("approval_id") or "")
            decision_id = str(payload.get("review_decision_id") or "")
            approval = (
                self.repo.get_approval(approval_id)
                if approval_id
                else self.repo.get_approval_for_job(job_id)
            )
            if job is None or approval is None or approval.opportunity_id != job_id:
                self.repo.ack_agent_event(
                    event_id, status="FAILED", error="vaga ou aprovação não encontrada"
                )
                counters["errors"] += 1
                continue

            # A varredura acima já marcou a vaga EXPIRED; ainda assim o evento
            # deve registrar o motivo real da reprovação, não só o status novo.
            stale = stale_reason(job, self.settings)
            if stale:
                motivo = f"fora da janela de recência: {stale}"
                self.repo.ack_agent_event(event_id, status="FAILED", error=motivo)
                counters["blocked"] += 1
                log_event(
                    "submit_worker_blocked",
                    job_id=job_id,
                    approval_id=approval.id,
                    reason=motivo,
                )
                continue

            bloqueio = submit_preflight(job, approval, self.settings, self.repo)
            if bloqueio:
                self.repo.ack_agent_event(event_id, status="FAILED", error=bloqueio)
                counters["blocked"] += 1
                log_event(
                    "submit_worker_blocked",
                    job_id=job_id,
                    approval_id=approval.id,
                    reason=bloqueio,
                )
                continue

            try:
                application = self.apply_agent.submit(job, approval, confirmed=True)
            except JobUnavailable as exc:
                # Vaga encerrada no portal não é falha do agente: encerra o evento
                # sem deixar a vaga na aba Erros da PWA.
                self.repo.ack_agent_event(event_id, status="ACK", error=str(exc)[:2000])
                counters["unavailable"] += 1
                log_event(
                    "submit_worker_unavailable",
                    job_id=job_id,
                    reason=str(exc)[:200],
                )
                continue
            except HumanActionRequired as exc:
                # Campo sensível sem evidência (salário, autorização, termo):
                # não é erro do agente nem envio confirmado. A vaga sai da fila
                # automática e espera o humano; o evento é ACK para não poluir
                # a aba de erros nem reenfileirar em laço.
                motivo = f"{exc.reason}: {exc.details or 'sem detalhes'}"
                job.status = JobStatus.REQUIRES_HUMAN_ACTION
                self.repo.update_job(job)
                self.repo.ack_agent_event(event_id, status="ACK", error=motivo[:2000])
                counters["blocked"] += 1
                barreira = str(exc.reason).lower() in {
                    "login",
                    "credencial",
                    "autenticação",
                    "landing externa",
                }
                detalhes = str(exc.details or "").lower()
                if "redirect" in detalhes or "redirecion" in detalhes:
                    barreira = True
                if barreira:
                    self._pause_auto_approval(f"sessão/landing: {exc.reason}")
                log_event(
                    "submit_worker_human_action_required",
                    job_id=job_id,
                    approval_id=approval.id,
                    reason=motivo[:500],
                )
                continue
            except BlockedByPlatformError as exc:
                # CAPTCHA/MFA/verificação: exige o humano no navegador logado.
                motivo = str(exc)[:2000]
                job.status = JobStatus.REQUIRES_HUMAN_ACTION
                self.repo.update_job(job)
                self.repo.ack_agent_event(event_id, status="ACK", error=motivo)
                counters["blocked"] += 1
                self._pause_auto_approval("bloqueio do portal")
                log_event(
                    "submit_worker_blocked_by_platform",
                    job_id=job_id,
                    approval_id=approval.id,
                    reason=motivo[:500],
                )
                continue
            except Exception as exc:
                # Falha inesperada não pode deixar a vaga QUALIFIED: senão o
                # autoenvio a reenfileiraria a cada ciclo. FAILED preserva o
                # motivo e permite reabrir explicitamente após análise.
                if job.status in {
                    JobStatus.QUALIFIED,
                    JobStatus.PENDING_APPROVAL,
                    JobStatus.APPLYING,
                }:
                    job.status = JobStatus.FAILED
                    self.repo.update_job(job)
                self.repo.ack_agent_event(
                    event_id, status="FAILED", error=f"{type(exc).__name__}: {exc}"
                )
                counters["errors"] += 1
                log_event(
                    "submit_worker_error",
                    job_id=job_id,
                    approval_id=approval.id,
                    error=f"{type(exc).__name__}: {exc}",
                )
                continue

            if application is None:
                # O portal não confirmou o envio: a candidatura pode ter sido
                # aceita. Não reenviar às cegas; pede verificação humana.
                job.status = JobStatus.REQUIRES_HUMAN_ACTION
                self.repo.update_job(job)
                self.repo.ack_agent_event(
                    event_id,
                    status="ACK",
                    error="envio não confirmado pelo portal; verificar manualmente",
                )
                counters["blocked"] += 1
                log_event(
                    "submit_worker_unconfirmed",
                    job_id=job_id,
                    approval_id=approval.id,
                )
                continue

            anexar = getattr(self.repo, "attach_evidence_to_review_decision", None)
            if decision_id and anexar is not None:
                try:
                    anexar(
                        decision_id,
                        [item.model_dump(mode="json") for item in application.evidence],
                    )
                except Exception as exc:
                    # A candidatura já está gravada; a PWA também lê evidências
                    # diretamente do Application. Não transforma sucesso em erro.
                    log_event(
                        "submit_worker_evidence_attach_failed",
                        job_id=job_id,
                        decision_id=decision_id,
                        error=f"{type(exc).__name__}: {exc}",
                    )

            self.repo.ack_agent_event(event_id)
            counters["submitted"] += 1
            log_event(
                "submit_worker_submitted",
                job_id=job_id,
                approval_id=approval.id,
                company=job.company,
            )
            if self.bus is not None:
                self.bus.emit(
                    "application.submitted",
                    job_id=job_id,
                    company=job.company,
                    title=job.title,
                )
        log_event("submit_worker_finished", **counters)
        return counters
