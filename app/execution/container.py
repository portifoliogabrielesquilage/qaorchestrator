"""Instâncias compartilhadas da Fase 3, construídas a partir da configuração."""

from app.core.audit import audit_log
from app.core.config import settings
from app.core.jobs import JobManager
from app.execution.approvals import ApprovalService
from app.execution.executor import CommandExecutor, ExecutionLimits
from app.execution.policy import CommandExecutionPolicy
from app.repositories.inspector import RepositoryInspector
from app.orchestration.orchestrator import QAOrchestrator
from app.orchestration.planner import VerificationPlanner
from app.orchestration.quality_gate import QualityGateEvaluator
from app.automation.service import AutomationService
from app.investigation.service import BugInvestigationService
from app.project_analysis.service import ProjectAnalysisService
from app.review.service import ReviewService
from app.security.service import SecurityScanService
from app.storage.audit_store import (
    ProjectAnalysisStore,
    AutomationProposalStore,
    BugInvestigationStore,
    JobStore,
    QARunStore,
    ReviewStore,
    SecurityScanStore,
    TestDesignStore,
)
from app.test_design.service import TestDesignService


def build_approval_service(inspector: RepositoryInspector) -> ApprovalService:
    store = QARunStore(settings.AUDIT_DB_PATH)
    audit_log.attach_store(store)
    executor = CommandExecutor(
        ExecutionLimits(
            timeout_seconds=settings.EXECUTION_TIMEOUT_SECONDS,
            max_output_bytes=settings.EXECUTION_MAX_OUTPUT_BYTES,
            max_memory_mb=settings.EXECUTION_MAX_MEMORY_MB,
            max_cpu_seconds=settings.EXECUTION_MAX_CPU_SECONDS,
            max_file_size_mb=settings.EXECUTION_MAX_FILE_SIZE_MB,
            max_concurrency=settings.EXECUTION_MAX_CONCURRENCY,
        ),
        sandbox_mode=settings.EXECUTION_SANDBOX_MODE,
        podman_cache_dir=settings.EXECUTION_PODMAN_CACHE_DIR,
        podman_prepare_deps=settings.EXECUTION_PODMAN_PREPARE_DEPS,
        podman_allow_network_on_prep=settings.EXECUTION_PODMAN_NETWORK_ON_PREP,
        podman_prep_timeout_seconds=settings.EXECUTION_PODMAN_PREP_TIMEOUT_SECONDS,
    )
    return ApprovalService(
        store=store,
        policy=CommandExecutionPolicy(),
        inspector=inspector,
        executor=executor,
        audit=audit_log,
        approval_ttl_seconds=settings.APPROVAL_TTL_SECONDS,
    )


def build_orchestrator(approvals: ApprovalService) -> QAOrchestrator:
    assert isinstance(approvals.store, QARunStore)
    return QAOrchestrator(
        store=approvals.store,
        inspector=approvals.inspector,
        approvals=approvals,
        planner=VerificationPlanner(approvals.policy),
        gate=QualityGateEvaluator(),
        audit=audit_log,
        security_scans=SecurityScanStore(approvals.store.db_path),
        bug_investigator=build_bug_investigation_service(approvals),
    )


def build_test_design_service(approvals: ApprovalService) -> TestDesignService:
    return TestDesignService(
        store=TestDesignStore(approvals.store.db_path),
        inspector=approvals.inspector,
        audit=audit_log,
    )


def build_automation_service(approvals: ApprovalService) -> AutomationService:
    return AutomationService(
        store=AutomationProposalStore(approvals.store.db_path),
        inspector=approvals.inspector,
        audit=audit_log,
        reviews=ReviewStore(approvals.store.db_path),
    )


def build_bug_investigation_service(approvals: ApprovalService) -> BugInvestigationService:
    return BugInvestigationService(
        store=BugInvestigationStore(approvals.store.db_path),
        inspector=approvals.inspector,
        audit=audit_log,
    )


def build_security_scan_service(approvals: ApprovalService) -> SecurityScanService:
    return SecurityScanService(
        store=SecurityScanStore(approvals.store.db_path),
        inspector=approvals.inspector,
        audit=audit_log,
    )


def build_review_service(approvals: ApprovalService) -> ReviewService:
    return ReviewService(
        store=ReviewStore(approvals.store.db_path),
        artifacts=AutomationProposalStore(approvals.store.db_path),
        inspector=approvals.inspector,
        audit=audit_log,
        investigations=BugInvestigationStore(approvals.store.db_path),
        scans=SecurityScanStore(approvals.store.db_path),
    )


def build_project_analysis_service(approvals: ApprovalService) -> ProjectAnalysisService:
    return ProjectAnalysisService(
        store=ProjectAnalysisStore(approvals.store.db_path),
        inspector=approvals.inspector,
        audit=audit_log,
    )


def build_job_manager(approvals: ApprovalService) -> JobManager:
    return JobManager(
        store=JobStore(approvals.store.db_path),
        audit=audit_log,
    )
