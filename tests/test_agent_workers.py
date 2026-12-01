"""Rotinas separadas de classificação e aplicação, com aprovação obrigatória."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.agents.application_worker import (
    ApplicationWorker,
    portal_knowledge,
    sort_for_application,
)
from src.agents.classification_worker import (
    ClassificationWorker,
    StreamingClassifier,
    sort_for_classification,
)
from src.agents.submit_worker import SubmitWorker, submit_preflight
from src.core.config import Settings
from src.core.errors import BlockedByPlatformError, HumanActionRequired, JobUnavailable
from src.core.events import EventBus
from src.core.state import JobStatus
from src.execution.web.site_patterns import SitePatternStore
from src.models.domain import ApprovalRequest, Company, JobOpportunity, QualificationResult
from src.shared.seed import TRUSTED_PORTALS


@pytest.fixture(autouse=True)
def _pause_state_isolado(tmp_path, monkeypatch):
    """Cada teste usa um arquivo de pausa proprio (sem estado entre testes)."""
    monkeypatch.setenv(
        "AI_JOB_AUTO_APPROVE_PAUSE_FILE", str(tmp_path / "auto_approve_pause.json")
    )


def _settings() -> Settings:
    return Settings.load()


def _trusted() -> Company:
    return Company(
        name="BairesDev",
        is_trusted_portal=True,
        trusted_portal_config=dict(TRUSTED_PORTALS["BairesDev"]),
    )


def _job(company: str, title: str, *, status: JobStatus = JobStatus.DISCOVERED, **kwargs):
    description = kwargs.pop(
        "description",
        "5+ years of .NET development. 100% remote work. "
        "Proven expertise in C#, ASP.NET and SQL Server.",
    )
    return JobOpportunity(
        company=company,
        title=title,
        location="Brazil (Remote)",
        description=description,
        status=status,
        posted_at=datetime.now() - timedelta(hours=1),
        posted_precision="hour",
        **kwargs,
    )


class StubRepo:
    def __init__(self, jobs: list[JobOpportunity], companies: list[Company] | None = None):
        self.jobs = {job.id: job for job in jobs}
        self.companies = companies or []
        self.updated: list[JobOpportunity] = []
        self.applications: set[str] = set()
        self.approvals: dict[str, ApprovalRequest] = {}
        self.events: dict[str, dict] = {}

    @staticmethod
    def normalize_company(name: str) -> str:
        return " ".join((name or "").lower().replace(" llc", "").split())

    def list_jobs(self, status=None, limit=None) -> list[JobOpportunity]:
        jobs = [
            job for job in self.jobs.values()
            if status is None or job.status in (status if isinstance(status, list) else [status])
        ]
        return jobs[:limit] if limit else jobs

    def list_companies(self) -> list[Company]:
        return list(self.companies)

    def get_company_by_name(self, name: str) -> Company | None:
        normalizado = self.normalize_company(name)
        return next(
            (c for c in self.companies if self.normalize_company(c.name) == normalizado),
            None,
        )

    def get_job(self, job_id: str) -> JobOpportunity | None:
        return self.jobs.get(job_id)

    def update_job(self, job: JobOpportunity) -> None:
        self.updated.append(job)

    def has_application_for(self, job_id: str) -> bool:
        return job_id in self.applications

    def get_approval_for_job(self, job_id: str) -> ApprovalRequest | None:
        return self.approvals.get(job_id)

    def get_approval(self, approval_id: str) -> ApprovalRequest | None:
        return next(
            (item for item in self.approvals.values() if item.id == approval_id), None
        )

    def create_approval(self, approval: ApprovalRequest) -> None:
        self.approvals[approval.opportunity_id] = approval

    def resolve_approval(
        self, approval_id: str, approved: bool
    ) -> ApprovalRequest | None:
        item = self.get_approval(approval_id)
        if item is None:
            return None
        item.status = "APPROVED" if approved else "REJECTED"
        item.resolved_at = datetime.now()
        return item

    def update_approval(self, approval: ApprovalRequest) -> None:
        self.approvals[approval.opportunity_id] = approval

    @staticmethod
    def agent_event_id(consumer: str, event_type: str, job_id: str) -> str:
        return f"{consumer}|{event_type}|{job_id}"

    def publish_agent_event(self, consumer, event_type, job_id, payload=None) -> bool:
        event_id = self.agent_event_id(consumer, event_type, job_id)
        existing = self.events.get(event_id)
        if existing and existing["status"] not in {"ACK", "FAILED"}:
            return False
        self.events[event_id] = {
            "id": event_id,
            "consumer": consumer,
            "event_type": event_type,
            "job_id": job_id,
            "payload": payload or {},
            "status": "PENDING",
            "error": "",
        }
        return True

    def claim_agent_events(self, consumer, limit=20, *, stale_after_seconds=900):
        claimed = []
        for event in self.events.values():
            if event["consumer"] != consumer or event["status"] != "PENDING":
                continue
            event["status"] = "PROCESSING"
            claimed.append(dict(event))
            if len(claimed) >= limit:
                break
        return claimed

    def ack_agent_event(self, event_id, *, status="ACK", error="") -> bool:
        if event_id not in self.events:
            return False
        self.events[event_id]["status"] = status
        self.events[event_id]["error"] = error
        return True


class RecordingQualification:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def _process_one(self, job: JobOpportunity) -> tuple[str, bool]:
        self.calls.append(job.id)
        job.status = JobStatus.QUALIFIED
        job.score = 88
        job.qualification = QualificationResult(
            score=88, breakdown={}, decision="APPLY", reasons=[]
        )
        return "APPLY", True


class RecordingFastLane:
    instances: list["RecordingFastLane"] = []

    def __init__(self, repo, settings, company_name="BairesDev") -> None:
        self.company_name = company_name
        self.calls: list[JobOpportunity] = []
        RecordingFastLane.instances.append(self)

    def qualify(self, job: JobOpportunity, config: dict) -> QualificationResult:
        self.calls.append(job)
        job.status = JobStatus.QUALIFIED
        job.score = 100
        result = QualificationResult(score=100, breakdown={}, decision="APPLY", reasons=[])
        job.qualification = result
        return result


class RecordingApplyAgent:
    def __init__(self) -> None:
        self.prepared: list[JobOpportunity] = []

    def prepare(self, job: JobOpportunity) -> ApprovalRequest:
        self.prepared.append(job)
        return ApprovalRequest(opportunity_id=job.id, company=job.company)

    def submit(self, *args, **kwargs):
        raise AssertionError("worker de aplicação NUNCA deve chamar submit")


class RecordingSubmitAgent:
    def __init__(self) -> None:
        self.calls: list[tuple[JobOpportunity, ApprovalRequest, bool]] = []

    def submit(self, job: JobOpportunity, approval: ApprovalRequest, *, confirmed: bool = False):
        self.calls.append((job, approval, confirmed))
        # Espelha o BrowserApplyAgent: o envio confirmado encerra a vaga.
        job.status = JobStatus.SUBMITTED
        job.has_applied = True
        return object()


def _approved_job(*, posted_at=None) -> tuple[JobOpportunity, ApprovalRequest]:
    job = _job("Acme", "Senior .NET Developer", status=JobStatus.PENDING_APPROVAL)
    job.score = 88
    job.qualification = QualificationResult(
        score=88, breakdown={}, decision="APPLY", reasons=[]
    )
    if posted_at is not None:
        job.posted_at = posted_at
    approval = ApprovalRequest(
        opportunity_id=job.id,
        company=job.company,
        title=job.title,
        status="APPROVED",
    )
    return job, approval


def test_classification_prioritizes_trusted_portal(monkeypatch: pytest.MonkeyPatch) -> None:
    trusted = _job("BairesDev", "Senior .NET Developer")
    other = _job("Acme", "Senior .NET Developer")
    empresas = {RepositoryNormalize(c.name): c for c in [_trusted()]}

    ordenadas = sort_for_classification(
        [other, trusted], empresas, {RepositoryNormalize("BairesDev")}
    )

    assert [job.id for job in ordenadas] == [trusted.id, other.id]


def RepositoryNormalize(name: str) -> str:
    return StubRepo.normalize_company(name)


def test_classification_orders_by_inclusion_not_publication() -> None:
    agora = datetime.now()
    inclusa_depois = _job("Acme", "Publicação antiga, inclusão recente")
    inclusa_depois.posted_at = agora - timedelta(days=5)
    inclusa_depois.created_at = agora - timedelta(minutes=1)

    inclusa_antes = _job("Acme", "Publicação recente, inclusão antiga")
    inclusa_antes.posted_at = agora - timedelta(minutes=1)
    inclusa_antes.created_at = agora - timedelta(days=5)

    ordenadas = sort_for_classification(
        [inclusa_antes, inclusa_depois], {}, set()
    )

    assert [job.id for job in ordenadas] == [inclusa_depois.id, inclusa_antes.id]


def test_classification_worker_uses_fast_lane_for_trusted_portal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    RecordingFastLane.instances.clear()
    monkeypatch.setattr("src.agents.classification_worker.FastLaneAgent", RecordingFastLane)
    job = _job("BairesDev", "Senior .NET Developer")
    repo = StubRepo([job], [_trusted()])
    bus = EventBus()
    events: list[str] = []
    bus.subscribe("*", lambda event: events.append(event.type))
    qualification = RecordingQualification()

    worker = ClassificationWorker(repo, _settings(), qualification, bus)
    counters = worker.run()

    assert counters == {
        "total": 1, "qualified": 1, "rejected": 0, "errors": 0, "known_portal": 1
    }
    assert qualification.calls == []
    assert len(RecordingFastLane.instances) == 1
    assert RecordingFastLane.instances[0].calls == [job]
    assert "job.qualified" in events
    assert "job.classified" in events
    # Handoff persistente para a máquina local com CDP.
    event_id = repo.agent_event_id("application", "job.qualified", job.id)
    assert repo.events[event_id]["status"] == "PENDING"
    assert repo.events[event_id]["payload"]["known_portal"] is True


def test_classification_worker_sends_other_companies_to_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _job("Acme", "Senior .NET Developer")
    repo = StubRepo([job], [_trusted()])
    qualification = RecordingQualification()
    worker = ClassificationWorker(repo, _settings(), qualification)

    counters = worker.run()

    assert counters["qualified"] == 1
    assert qualification.calls == [job.id]


def test_pending_limits_residuals_by_age() -> None:
    recente = _job("Acme", "Recente")
    antiga = _job("Acme", "Antiga")
    antiga.created_at = datetime.now() - timedelta(hours=3)
    worker = ClassificationWorker(
        StubRepo([antiga, recente]), _settings(), RecordingQualification()
    )

    assert [job.id for job in worker.pending(max_age_minutes=60)] == [recente.id]


def test_safety_net_expires_stale_jobs_and_caps_residuals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class UpdatingRepo(StubRepo):
        def update_job(self, job: JobOpportunity) -> None:
            super().update_job(job)
            self.jobs[job.id] = job

    antiga = _job("Acme", "Antiga")
    antiga.created_at = datetime.now() - timedelta(hours=8)
    recente = _job("Acme", "Recente")
    repo = UpdatingRepo([antiga, recente])
    qualification = RecordingQualification()
    worker = ClassificationWorker(repo, _settings(), qualification)
    monkeypatch.setattr(
        "src.agents.classification_worker.runner_healthy", lambda settings: True
    )

    counters = worker.run_safety_net()

    assert counters["expired"] == 1
    assert antiga.status == JobStatus.EXPIRED
    assert recente.status == JobStatus.QUALIFIED
    assert qualification.calls == [recente.id]


def test_classification_worker_expires_stale_job_before_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class UpdatingRepo(StubRepo):
        def update_job(self, job: JobOpportunity) -> None:
            super().update_job(job)
            self.jobs[job.id] = job

    antiga = _job("Acme", "Vaga antiga")
    antiga.posted_at = datetime.now() - timedelta(hours=200)
    repo = UpdatingRepo([antiga])
    qualification = RecordingQualification()
    worker = ClassificationWorker(repo, _settings(), qualification)

    counters = worker.run()

    assert counters["rejected"] == 1
    assert qualification.calls == []
    assert antiga.status == JobStatus.EXPIRED
    assert antiga.qualification is not None
    assert antiga.qualification.decision == "SKIP"


def test_streaming_classifier_classifies_on_discovered_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = _job("Acme", "Senior .NET Developer")
    repo = StubRepo([job])
    bus = EventBus()
    worker = ClassificationWorker(repo, _settings(), RecordingQualification(), bus)
    monkeypatch.setattr(
        "src.agents.classification_worker.runner_healthy", lambda settings: True
    )
    streaming = StreamingClassifier(worker, bus)
    try:
        bus.emit("job.discovered", job_id=job.id, company=job.company)
        assert streaming.drain(timeout_seconds=10)
        assert streaming.counters["qualified"] == 1
        event_id = repo.agent_event_id("application", "job.qualified", job.id)
        assert repo.events[event_id]["status"] == "PENDING"
    finally:
        streaming.close()


def test_application_worker_only_wakes_on_apply_events() -> None:
    bus = EventBus()
    repo = StubRepo([])
    worker = ApplicationWorker(repo, _settings(), RecordingApplyAgent(), bus)

    bus.emit("job.classified", job_id="skip-1", decision="SKIP")
    bus.emit("job.qualified", job_id="apply-1", decision="APPLY")
    assert worker.notified == {"apply-1"}

    worker.run()
    assert worker.notified == set()


def test_application_preflight_blocks_ineligible_currency() -> None:
    job = _job(
        "BairesDev",
        "Senior .NET Developer",
        status=JobStatus.QUALIFIED,
        description="100% remote. Salary CHF 120000. C# and .NET.",
    )
    repo = StubRepo([job], [_trusted()])
    worker = ApplicationWorker(repo, _settings(), RecordingApplyAgent())

    assert worker.preflight(job) == "moeda não elegível: CHF"


def test_application_worker_prepares_and_never_submits() -> None:
    job = _job("BairesDev", "Senior .NET Developer", status=JobStatus.QUALIFIED)
    repo = StubRepo([job], [_trusted()])
    agent = RecordingApplyAgent()
    bus = EventBus()
    events: list[str] = []
    bus.subscribe("*", lambda event: events.append(event.type))
    worker = ApplicationWorker(repo, _settings(), agent, bus)

    counters = worker.run()

    assert counters["prepared"] == 1
    assert counters["errors"] == 0
    assert agent.prepared == [job]
    assert "application.prepared" in events
    assert job.status == JobStatus.QUALIFIED  # o prepare é quem muda para PENDING_APPROVAL


def test_application_prioritizes_known_portal() -> None:
    settings = _settings()
    patterns = SitePatternStore(settings.resolve("data/site_patterns.json"))
    known = _job("BairesDev", "Senior .NET Developer", status=JobStatus.QUALIFIED)
    unknown = _job("Acme", "Senior .NET Developer", status=JobStatus.QUALIFIED)

    ordenadas = sort_for_application(
        [unknown, known], settings, patterns, set(), {RepositoryNormalize(c.name): c for c in [_trusted()]}
    )

    assert [job.id for job in ordenadas] == [known.id, unknown.id]
    portal_known = portal_knowledge(known, _trusted(), settings, patterns)
    assert portal_known["known_portal"] is True
    assert portal_known["route"] == "known_portal"


def test_application_consumes_and_acks_outbox_event() -> None:
    job = _job("BairesDev", "Senior .NET Developer", status=JobStatus.QUALIFIED)
    repo = StubRepo([job], [_trusted()])
    repo.publish_agent_event("application", "job.qualified", job.id, {"score": 100})
    agent = RecordingApplyAgent()
    worker = ApplicationWorker(repo, _settings(), agent)

    counters = worker.run()

    event_id = repo.agent_event_id("application", "job.qualified", job.id)
    assert counters["events"] == 1
    assert counters["prepared"] == 1
    assert agent.prepared == [job]
    assert repo.events[event_id]["status"] == "ACK"


def test_outbox_event_for_job_out_of_queue_is_dropped() -> None:
    repo = StubRepo([])
    repo.publish_agent_event("application", "job.qualified", "vaga-antiga")
    worker = ApplicationWorker(repo, _settings(), RecordingApplyAgent())

    counters = worker.run()

    event_id = repo.agent_event_id("application", "job.qualified", "vaga-antiga")
    assert counters["events"] == 1
    assert counters["total"] == 0
    assert repo.events[event_id]["status"] == "ACK"


def test_submit_worker_sends_only_after_review_check() -> None:
    job, approval = _approved_job()
    repo = StubRepo([job])
    repo.approvals[job.id] = approval
    repo.publish_agent_event(
        "apply_submit", "review.approved", job.id, {"approval_id": approval.id}
    )
    agent = RecordingSubmitAgent()
    bus = EventBus()
    events: list[str] = []
    bus.subscribe("*", lambda event: events.append(event.type))

    counters = SubmitWorker(repo, _settings(), agent, bus).run()

    event_id = repo.agent_event_id("apply_submit", "review.approved", job.id)
    assert counters == {
        "events": 1, "submitted": 1, "blocked": 0, "unavailable": 0, "errors": 0
    }
    assert [(item[0].id, item[1].id, item[2]) for item in agent.calls] == [
        (job.id, approval.id, True)
    ]
    assert repo.events[event_id]["status"] == "ACK"
    assert "application.submitted" in events


def test_submit_worker_closes_unavailable_job_without_error() -> None:
    job, approval = _approved_job()
    repo = StubRepo([job])
    repo.approvals[job.id] = approval
    repo.publish_agent_event(
        "apply_submit", "review.approved", job.id, {"approval_id": approval.id}
    )

    class UnavailableAgent:
        def submit(self, *_args, **_kwargs):
            raise JobUnavailable("a vaga não aceita mais candidaturas")

    counters = SubmitWorker(repo, _settings(), UnavailableAgent()).run()
    event_id = repo.agent_event_id("apply_submit", "review.approved", job.id)

    assert counters["unavailable"] == 1
    assert counters["errors"] == 0
    assert repo.events[event_id]["status"] == "ACK"


def test_submit_worker_revalidates_recency_before_sending() -> None:
    job, approval = _approved_job(posted_at=datetime.now() - timedelta(days=5))
    repo = StubRepo([job])
    repo.approvals[job.id] = approval
    repo.publish_agent_event(
        "apply_submit", "review.approved", job.id, {"approval_id": approval.id}
    )
    agent = RecordingSubmitAgent()

    counters = SubmitWorker(repo, _settings(), agent).run()

    event_id = repo.agent_event_id("apply_submit", "review.approved", job.id)
    assert counters == {
        "events": 1, "submitted": 0, "blocked": 1, "unavailable": 0, "errors": 0
    }
    assert agent.calls == []
    assert repo.events[event_id]["status"] == "FAILED"
    assert "recência" in repo.events[event_id]["error"]


def test_direct_approval_from_qualified_job_is_submitted_without_prepare_step() -> None:
    job, approval = _approved_job()
    job.status = JobStatus.QUALIFIED  # clique único na PWA, sem PENDING_APPROVAL
    approval.answers = []  # aprovação mínima criada pelo clique
    repo = StubRepo([job])
    repo.approvals[job.id] = approval
    repo.publish_agent_event(
        "apply_submit",
        "review.approved",
        job.id,
        {"approval_id": approval.id, "review_decision_id": "decision-1"},
    )
    agent = RecordingSubmitAgent()

    assert submit_preflight(job, approval, _settings(), repo) is None

    counters = SubmitWorker(repo, _settings(), agent).run()

    assert counters == {
        "events": 1, "submitted": 1, "blocked": 0, "unavailable": 0, "errors": 0
    }
    assert [(item[0].id, item[1].id, item[2]) for item in agent.calls] == [
        (job.id, approval.id, True)
    ]


def test_submit_preflight_rejects_partial_remote_and_hybrid_description() -> None:
    job, approval = _approved_job()
    job.status = JobStatus.QUALIFIED
    repo = StubRepo([job])
    repo.approvals[job.id] = approval

    job.description = "Full-Stack Developer - 80% Remote."
    bloqueio = submit_preflight(job, approval, _settings(), repo)
    assert bloqueio is not None
    assert "remoto" in bloqueio

    job.description = (
        "Flexible environment: the office, your home, or a blend of both. Remote-first."
    )
    bloqueio = submit_preflight(job, approval, _settings(), repo)
    assert bloqueio is not None
    assert "remoto" in bloqueio


def _high_score_job() -> JobOpportunity:
    job = _job("BairesDev", "Senior .NET Developer", status=JobStatus.QUALIFIED)
    job.score = 96
    job.qualification = QualificationResult(
        score=96, breakdown={}, decision="APPLY", reasons=[]
    )
    return job


def test_submit_worker_auto_approves_and_sends_high_score_job() -> None:
    job = _high_score_job()
    repo = StubRepo([job], [_trusted()])
    agent = RecordingSubmitAgent()

    counters = SubmitWorker(repo, _settings(), agent).run()

    approval = repo.approvals[job.id]
    assert approval.status == "APPROVED"
    assert approval.answers == []
    assert [(item[0].id, item[2]) for item in agent.calls] == [(job.id, True)]
    assert counters == {
        "events": 1, "submitted": 1, "blocked": 0, "unavailable": 0, "errors": 0
    }
    assert repo.events[
        repo.agent_event_id("apply_submit", "review.approved", job.id)
    ]["status"] == "ACK"


def test_submit_worker_does_not_auto_approve_below_threshold() -> None:
    job = _high_score_job()
    job.score = 89
    job.qualification = QualificationResult(
        score=89, breakdown={}, decision="APPLY", reasons=[]
    )
    repo = StubRepo([job], [_trusted()])
    agent = RecordingSubmitAgent()

    counters = SubmitWorker(repo, _settings(), agent).run()

    assert repo.approvals == {}
    assert agent.calls == []
    assert counters == {
        "events": 0, "submitted": 0, "blocked": 0, "unavailable": 0, "errors": 0
    }


def test_submit_worker_never_overrides_rejected_approval() -> None:
    job = _high_score_job()
    repo = StubRepo([job], [_trusted()])
    repo.approvals[job.id] = ApprovalRequest(
        opportunity_id=job.id, company=job.company, status="REJECTED"
    )
    agent = RecordingSubmitAgent()

    counters = SubmitWorker(repo, _settings(), agent).run()

    assert repo.approvals[job.id].status == "REJECTED"
    assert agent.calls == []
    assert counters["events"] == 0


def test_submit_worker_marks_job_for_human_action_without_failing_event() -> None:
    job = _high_score_job()
    repo = StubRepo([job], [_trusted()])

    class HumanAgent:
        def submit(self, *_args, **_kwargs):
            raise HumanActionRequired(
                "campo de formulário", "salário desejado não tem evidência no perfil"
            )

    counters = SubmitWorker(repo, _settings(), HumanAgent()).run()

    event_id = repo.agent_event_id("apply_submit", "review.approved", job.id)
    assert job.status == JobStatus.REQUIRES_HUMAN_ACTION
    assert repo.events[event_id]["status"] == "ACK"
    assert "salário" in repo.events[event_id]["error"]
    assert counters == {
        "events": 1, "submitted": 0, "blocked": 1, "unavailable": 0, "errors": 0
    }


def test_submit_worker_marks_job_for_human_action_on_captcha() -> None:
    job = _high_score_job()
    repo = StubRepo([job], [_trusted()])

    class BlockedAgent:
        def submit(self, *_args, **_kwargs):
            raise BlockedByPlatformError("verificação/CAPTCHA durante a candidatura")

    counters = SubmitWorker(repo, _settings(), BlockedAgent()).run()

    event_id = repo.agent_event_id("apply_submit", "review.approved", job.id)
    assert job.status == JobStatus.REQUIRES_HUMAN_ACTION
    assert repo.events[event_id]["status"] == "ACK"
    assert counters["blocked"] == 1


def test_human_action_job_can_resume_applying() -> None:
    from src.core.state import can_transition

    assert can_transition(JobStatus.REQUIRES_HUMAN_ACTION, JobStatus.APPLYING)


def test_auto_approval_pauses_after_login_barrier() -> None:
    job = _high_score_job()
    repo = StubRepo([job], [_trusted()])

    class LoginBarrierAgent:
        def submit(self, *_args, **_kwargs):
            raise HumanActionRequired(
                "login", "o portal pediu login; faça login no navegador"
            )

    SubmitWorker(repo, _settings(), LoginBarrierAgent()).run()
    assert job.status == JobStatus.REQUIRES_HUMAN_ACTION

    outra = _high_score_job()
    repo.jobs[outra.id] = outra
    agent = RecordingSubmitAgent()

    # Um NOVO worker (equivalente a restart do container) deve continuar pausado.
    counters = SubmitWorker(repo, _settings(), agent).run()

    assert outra.id not in repo.approvals
    assert agent.calls == []
    assert counters["events"] == 0


def test_auto_approval_pauses_after_redirect_loop() -> None:
    job = _high_score_job()
    repo = StubRepo([job], [_trusted()])

    class RedirectAgent:
        def submit(self, *_args, **_kwargs):
            raise HumanActionRequired(
                "landing externa",
                "erro de redirecionamento infinito (ERR_TOO_MANY_REDIRECTS) do LinkedIn",
            )

    worker = SubmitWorker(repo, _settings(), RedirectAgent())
    worker.run()
    assert job.status == JobStatus.REQUIRES_HUMAN_ACTION

    outra = _high_score_job()
    repo.jobs[outra.id] = outra
    agent = RecordingSubmitAgent()
    worker.apply_agent = agent

    counters = worker.run()

    assert outra.id not in repo.approvals
    assert agent.calls == []
    assert counters["events"] == 0


def test_auto_approval_sends_one_high_score_job_per_cycle() -> None:
    primeira = _high_score_job()
    segunda = _high_score_job()
    repo = StubRepo([primeira, segunda], [_trusted()])
    agent = RecordingSubmitAgent()
    worker = SubmitWorker(repo, _settings(), agent)

    worker.run()

    assert primeira.id in repo.approvals
    assert segunda.id not in repo.approvals
    assert [item[0].id for item in agent.calls] == [primeira.id]

    worker.run()

    assert segunda.id in repo.approvals
    assert [item[0].id for item in agent.calls] == [primeira.id, segunda.id]

