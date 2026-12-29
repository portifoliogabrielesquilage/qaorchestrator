"""Interface TUI (Textual) fluida para o QA Agent Ecosystem."""

import asyncio
from typing import Any

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    Markdown,
    Select,
    Static,
    TabbedContent,
    TabPane,
)

from app.cli.client import QAClient, QAClientError


def _format_run_detail(report: dict[str, Any]) -> str:
    run = report.get("run") or {}
    gate = report.get("quality_gate") or {}
    steps = " → ".join(s.get("to_state", "?") for s in report.get("steps") or [])
    bi = report.get("bug_investigation") or {}
    analysis = (report.get("analysis") or {}).get("final_analysis") or {}
    lines = [
        f"# Sessão `{run.get('id', '?')}` — {run.get('project_name', '')}",
        f"- **Estado:** `{run.get('state', '?')}`",
        f"- **Repositório:** `{run.get('repository_path', '')}`",
        f"- **Veredito Quality Gate:** `{gate.get('verdict', 'pendente')}`",
        f"- **Fluxo:** {steps or '—'}",
    ]
    if gate.get("verdict") == "INCONCLUSIVE":
        lines.append(
            "\n> **Dica:** Veredito `INCONCLUSIVE`. Use o botão **Acionar Project Analyst** "
            "para uma análise profunda do código e da suíte de testes."
        )
    if analysis.get("analysis"):
        lines.append("\n## Análise Final\n" + str(analysis["analysis"]))
    elif (report.get("analysis") or {}).get("context_analysis"):
        lines.append("\n## Análise de Contexto\n" + str(report["analysis"]["context_analysis"]))
    if bi.get("id"):
        lines.append(f"\n## Bug Investigator (`{bi['id']}`)\n" + str(bi.get("report") or ""))
    return "\n".join(lines)


class QAOrchestratorApp(App[None]):
    TITLE = "QA Agent Ecosystem — TUI"
    SUB_TITLE = "Orquestração local com aprovação humana"
    CSS = """
    Screen { layout: vertical; }
    .card { border: round $accent; padding: 1 2; margin: 0 0 1 0; height: auto; }
    .row { height: auto; margin: 0 0 1 0; }
    .row Input { width: 1fr; margin-right: 1; }
    .row Button { margin-right: 1; }
    .half { width: 1fr; }
    DataTable { height: 12; margin: 0 0 1 0; }
    VerticalScroll { border: round $surface; padding: 1 2; height: 1fr; }
    #status-line { color: $text-muted; margin: 0 0 1 0; }
    #report-kind { width: 28; margin-right: 1; }
    """
    BINDINGS = [
        Binding("r", "refresh_all", "Atualizar"),
        Binding("1", "show_tab('tab-dashboard')", "Painel"),
        Binding("2", "show_tab('tab-runs')", "Sessões"),
        Binding("3", "show_tab('tab-approvals')", "Aprovações"),
        Binding("4", "show_tab('tab-jobs')", "Jobs"),
        Binding("5", "show_tab('tab-reports')", "Relatórios"),
        Binding("q", "quit", "Sair"),
    ]

    def __init__(self, client: QAClient) -> None:
        super().__init__()
        self.client = client
        self._selected_run: dict[str, Any] | None = None
        self._selected_request_id: str | None = None
        self._selected_job_id: str | None = None
        self._selected_report_kind: str = "project_analyses"
        self._selected_report_id: str | None = None
        self._runs_cache: list[dict[str, Any]] = []
        self._requests_cache: list[dict[str, Any]] = []
        self._jobs_cache: list[dict[str, Any]] = []
        self._reports_cache: list[dict[str, Any]] = []
        self._sse_task: asyncio.Task[None] | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent(id="tabs"):
            with TabPane("1. Painel", id="tab-dashboard"):
                yield Static("Conectando à API...", id="health-card", classes="card")
                with Vertical(classes="card"):
                    yield Label("Iniciar nova sessão / análise (modo assíncrono)")
                    with Horizontal(classes="row"):
                        yield Input(placeholder="Caminho do repositório autorizado", id="in-repo")
                        yield Input(placeholder="Nome do projeto", id="in-project")
                    with Horizontal(classes="row"):
                        yield Input(placeholder="Objetivo da análise", id="in-objective")
                        yield Input(value="operador", placeholder="Solicitante", id="in-requester")
                    with Horizontal(classes="row"):
                        yield Button("Iniciar QA Run", id="btn-new-run", variant="primary")
                        yield Button("Iniciar Project Analyst", id="btn-new-pa", variant="success")
                        yield Button("Atualizar tudo", id="btn-refresh")
                yield Static("", id="status-line")

            with TabPane("2. Sessões QA", id="tab-runs"):
                yield DataTable(id="tbl-runs")
                with Horizontal(classes="row"):
                    yield Button("Avançar sessão", id="btn-advance-run", variant="primary")
                    yield Button("Acionar Project Analyst", id="btn-run-pa", variant="warning")
                with VerticalScroll():
                    yield Markdown("Selecione uma sessão para ver detalhes.", id="md-run-detail")

            with TabPane("3. Aprovações", id="tab-approvals"):
                yield DataTable(id="tbl-approvals")
                with Horizontal(classes="row"):
                    yield Input(
                        value=self.client.approval_token,
                        password=True,
                        placeholder="X-Approval-Token (em memória)",
                        id="in-token",
                    )
                    yield Input(value="operador", placeholder="Aprovador", id="in-decider")
                    yield Input(placeholder="Nota / justificativa", id="in-note")
                with Horizontal(classes="row"):
                    yield Button("Aprovar selecionada", id="btn-approve", variant="success")
                    yield Button("Rejeitar selecionada", id="btn-reject", variant="error")

            with TabPane("4. Jobs", id="tab-jobs"):
                yield DataTable(id="tbl-jobs")
                with Horizontal(classes="row"):
                    yield Button("Acompanhar via SSE", id="btn-watch-job", variant="primary")
                    yield Button("Cancelar job", id="btn-cancel-job", variant="error")
                with VerticalScroll():
                    yield Static("Selecione um job para acompanhar o progresso.", id="job-live-log")

            with TabPane("5. Relatórios", id="tab-reports"):
                with Horizontal(classes="row"):
                    yield Select(
                        [
                            ("Project Analyst (PA-*)", "project_analyses"),
                            ("Bug Investigator (BI-*)", "bug_investigations"),
                            ("Security Tester (SS-*)", "security_scans"),
                            ("Automation (AP-*)", "proposals"),
                        ],
                        value="project_analyses",
                        id="report-kind",
                        allow_blank=False,
                    )
                    yield Button("Carregar lista", id="btn-load-reports")
                    yield Button("Validar no Sandbox", id="btn-validate-ap", variant="warning")
                    yield Button("Aplicar Diff no Repo", id="btn-apply-ap", variant="success")
                yield DataTable(id="tbl-reports")
                with VerticalScroll():
                    yield Markdown("Selecione um relatório para visualizar.", id="md-report-view")
        yield Footer()

    async def on_mount(self) -> None:
        self._setup_tables()
        await self.action_refresh_all()

    async def on_unmount(self) -> None:
        self._stop_sse()

    def _setup_tables(self) -> None:
        runs_tbl = self.query_one("#tbl-runs", DataTable)
        runs_tbl.cursor_type = "row"
        runs_tbl.add_columns("ID", "Estado", "Projeto", "Veredito", "Repositório")

        app_tbl = self.query_one("#tbl-approvals", DataTable)
        app_tbl.cursor_type = "row"
        app_tbl.add_columns("ID", "Status", "Comando", "Repositório")

        jobs_tbl = self.query_one("#tbl-jobs", DataTable)
        jobs_tbl.cursor_type = "row"
        jobs_tbl.add_columns("ID", "Tipo", "Status", "Progresso", "Target")

        rep_tbl = self.query_one("#tbl-reports", DataTable)
        rep_tbl.cursor_type = "row"
        rep_tbl.add_columns("ID", "Status", "Criado em", "Repositório")

    def action_show_tab(self, tab_id: str) -> None:
        self.query_one("#tabs", TabbedContent).active = tab_id

    async def action_refresh_all(self) -> None:
        await asyncio.gather(
            self._refresh_health(),
            self._refresh_runs(),
            self._refresh_approvals(),
            self._refresh_jobs(),
            self._refresh_reports(),
        )

    def _set_status(self, message: str, *, severity: str = "information") -> None:
        self.query_one("#status-line", Static).update(message)
        self.notify(message, severity=severity)  # type: ignore[arg-type]

    def _current_token(self) -> str:
        return self.query_one("#in-token", Input).value.strip()

    async def _refresh_health(self) -> None:
        card = self.query_one("#health-card", Static)
        try:
            health = await self.client.health()
            profile = (health.get("llm_profile") or {}).get("name", "?")
            card.update(
                f"API: {health.get('api')}  |  "
                f"Modelo: {health.get('llm_model')} ({health.get('llm_provider')}, perfil: {profile})  |  "
                f"LLM: {health.get('llm')}  |  URL: {self.client.base_url}"
            )
        except QAClientError as error:
            card.update(f"API indisponível em {self.client.base_url}: {error}")

    async def _refresh_runs(self) -> None:
        table = self.query_one("#tbl-runs", DataTable)
        try:
            runs = await self.client.list_runs()
        except QAClientError:
            return
        self._runs_cache = runs
        table.clear()
        for run in runs:
            verdict = (run.get("quality_gate") or {}).get("verdict") or "—"
            table.add_row(run["id"], run["state"], run["project_name"], verdict, run["repository_path"], key=run["id"])

    async def _refresh_approvals(self) -> None:
        table = self.query_one("#tbl-approvals", DataTable)
        try:
            requests = await self.client.list_requests()
        except QAClientError:
            return
        self._requests_cache = requests
        table.clear()
        for req in requests:
            cmd = " ".join([req.get("command", ""), *(req.get("arguments") or [])]).strip()
            table.add_row(req["id"], req["status"], cmd, req.get("repository_path", ""), key=req["id"])

    async def _refresh_jobs(self) -> None:
        try:
            jobs = await self.client.list_jobs()
        except QAClientError:
            return
        self._jobs_cache = jobs
        self._render_jobs_table()

    def _render_jobs_table(self) -> None:
        table = self.query_one("#tbl-jobs", DataTable)
        table.clear()
        for job in self._jobs_cache:
            prog = job.get("progress") or {}
            prog_txt = prog.get("step", "—")
            if prog.get("current") is not None and prog.get("total"):
                prog_txt = f"{prog_txt} ({prog['current']}/{prog['total']})"
            table.add_row(
                job["id"], job["kind"], job["status"], prog_txt, job.get("target_id") or "—", key=job["id"]
            )

    def _apply_job_event(self, event: dict[str, Any]) -> None:
        """Atualiza o cache e a tabela com o snapshot recebido pelo SSE."""
        job_id = event.get("id")
        if not job_id:
            return
        cached = next((job for job in self._jobs_cache if job.get("id") == job_id), None)
        if cached is None:
            self._jobs_cache.insert(0, event.copy())
        else:
            cached.update(event)
        self._render_jobs_table()

    async def _refresh_reports(self) -> None:
        table = self.query_one("#tbl-reports", DataTable)
        kind = self._selected_report_kind
        try:
            if kind == "project_analyses":
                items = await self.client.list_project_analyses()
            elif kind == "bug_investigations":
                items = await self.client.list_bug_investigations()
            elif kind == "security_scans":
                items = await self.client.list_security_scans()
            else:
                items = await self.client.list_proposals()
        except QAClientError:
            return
        self._reports_cache = items
        table.clear()
        for item in items:
            table.add_row(
                item["id"],
                item.get("status", "—"),
                str(item.get("created_at", ""))[:19],
                item.get("repository_path", ""),
                key=item["id"],
            )

    def _stop_sse(self) -> None:
        if self._sse_task and not self._sse_task.done():
            self._sse_task.cancel()
        self._sse_task = None

    def _watch_job(self, job_id: str) -> None:
        self._stop_sse()
        self._selected_job_id = job_id
        log = self.query_one("#job-live-log", Static)
        log.update(f"Conectando SSE em {job_id}...")

        async def _listen() -> None:
            lines: list[str] = []
            try:
                async for event in self.client.stream_job_events(job_id):
                    if event.get("heartbeat"):
                        continue
                    self._apply_job_event(event)
                    prog = event.get("progress") or {}
                    extra = f" ({prog['current']}/{prog['total']})" if prog.get("total") else ""
                    lines.append(
                        f"[{event.get('status')}] {prog.get('step', '')}{extra} {prog.get('message', '')}"
                    )
                    log.update("\n".join(lines[-25:]))
                await self.action_refresh_all()
            except asyncio.CancelledError:
                return
            except QAClientError as error:
                log.update(f"Erro SSE: {error}")

        self._sse_task = asyncio.create_task(_listen())

    # Eventos da UI ------------------------------------------------------------

    async def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        key = str(event.row_key.value)
        table_id = event.data_table.id
        if table_id == "tbl-runs":
            self._selected_run = next((r for r in self._runs_cache if r["id"] == key), None)
            try:
                report = await self.client.get_run_report(key)
                self.query_one("#md-run-detail", Markdown).update(_format_run_detail(report))
            except QAClientError as error:
                self._set_status(str(error), severity="error")
        elif table_id == "tbl-approvals":
            self._selected_request_id = key
        elif table_id == "tbl-jobs":
            self._selected_job_id = key
            self._watch_job(key)
        elif table_id == "tbl-reports":
            self._selected_report_id = key
            await self._load_selected_report(key)

    async def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "report-kind" and event.value is not None:
            self._selected_report_kind = str(event.value)
            self._selected_report_id = None
            await self._refresh_reports()

    async def _load_selected_report(self, item_id: str) -> None:
        viewer = self.query_one("#md-report-view", Markdown)
        try:
            kind = self._selected_report_kind
            if kind == "project_analyses":
                content = await self.client.get_project_analysis_report(item_id)
            elif kind == "bug_investigations":
                content = await self.client.get_bug_investigation_report(item_id)
            elif kind == "security_scans":
                content = await self.client.get_security_scan_report(item_id)
            else:
                diff = await self.client.get_proposal_diff(item_id)
                content = f"# Proposta `{item_id}`\n\n```diff\n{diff}\n```"
            viewer.update(content)
        except QAClientError as error:
            viewer.update(f"Erro ao carregar `{item_id}`: {error}")

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        btn = event.button.id
        if btn == "btn-refresh" or btn == "btn-load-reports":
            await self.action_refresh_all()
            return
        if btn == "btn-new-run":
            await self._handle_new_run()
        elif btn == "btn-new-pa":
            await self._handle_new_pa()
        elif btn == "btn-advance-run":
            await self._handle_advance_run()
        elif btn == "btn-run-pa":
            await self._handle_pa_from_run()
        elif btn == "btn-approve":
            await self._handle_decision(approve=True)
        elif btn == "btn-reject":
            await self._handle_decision(approve=False)
        elif btn == "btn-watch-job" and self._selected_job_id:
            self._watch_job(self._selected_job_id)
        elif btn == "btn-cancel-job":
            await self._handle_cancel_job()
        elif btn == "btn-validate-ap":
            await self._handle_validate_ap()
        elif btn == "btn-apply-ap":
            await self._handle_apply_ap()

    async def _handle_new_run(self) -> None:
        repo = self.query_one("#in-repo", Input).value.strip()
        project = self.query_one("#in-project", Input).value.strip() or "projeto"
        objective = self.query_one("#in-objective", Input).value.strip() or "Avaliar qualidade"
        requester = self.query_one("#in-requester", Input).value.strip() or "operador"
        if not repo:
            self._set_status("Informe o caminho do repositório.", severity="warning")
            return
        try:
            job = await self.client.create_run(
                repository_path=repo, project_name=project, objective=objective, requested_by=requester
            )
            self._set_status(f"Job {job['id']} criado para {job.get('target_id')}.")
            await self._refresh_jobs()
            await self._refresh_runs()
            self._watch_job(job["id"])
        except QAClientError as error:
            self._set_status(str(error), severity="error")

    async def _handle_new_pa(self) -> None:
        repo = self.query_one("#in-repo", Input).value.strip()
        requester = self.query_one("#in-requester", Input).value.strip() or "operador"
        if not repo:
            self._set_status("Informe o caminho do repositório.", severity="warning")
            return
        try:
            job = await self.client.create_project_analysis(repository_path=repo, requested_by=requester)
            self._set_status(f"Project Analyst enfileirado: {job['id']}.")
            await self._refresh_jobs()
            self._watch_job(job["id"])
        except QAClientError as error:
            self._set_status(str(error), severity="error")

    async def _handle_advance_run(self) -> None:
        if not self._selected_run:
            self._set_status("Selecione uma sessão primeiro.", severity="warning")
            return
        try:
            job = await self.client.advance_run(self._selected_run["id"])
            self._set_status(f"Avanço enfileirado: {job['id']}.")
            await self._refresh_jobs()
            self._watch_job(job["id"])
        except QAClientError as error:
            self._set_status(str(error), severity="error")

    async def _handle_pa_from_run(self) -> None:
        if not self._selected_run:
            self._set_status("Selecione uma sessão primeiro.", severity="warning")
            return
        try:
            job = await self.client.create_project_analysis(
                repository_path=self._selected_run["repository_path"],
                requested_by=self._selected_run.get("requested_by") or "operador",
            )
            self._set_status(f"Project Analyst enfileirado para {self._selected_run['id']}: {job['id']}.")
            await self._refresh_jobs()
            self._watch_job(job["id"])
        except QAClientError as error:
            self._set_status(str(error), severity="error")

    async def _handle_decision(self, *, approve: bool) -> None:
        if not self._selected_request_id:
            self._set_status("Selecione uma solicitação EXR-*.", severity="warning")
            return
        decider = self.query_one("#in-decider", Input).value.strip() or "operador"
        note = self.query_one("#in-note", Input).value.strip()
        token = self._current_token()
        try:
            if approve:
                await self.client.approve_request(
                    self._selected_request_id, decided_by=decider, note=note, token=token
                )
                self._set_status(f"{self._selected_request_id} aprovada.")
            else:
                await self.client.reject_request(
                    self._selected_request_id, decided_by=decider, note=note, token=token
                )
                self._set_status(f"{self._selected_request_id} rejeitada.")
            await self._refresh_approvals()
        except QAClientError as error:
            self._set_status(str(error), severity="error")

    async def _handle_cancel_job(self) -> None:
        if not self._selected_job_id:
            self._set_status("Selecione um job.", severity="warning")
            return
        try:
            await self.client.cancel_job(self._selected_job_id)
            self._set_status(f"Job {self._selected_job_id} cancelado.")
            await self._refresh_jobs()
        except QAClientError as error:
            self._set_status(str(error), severity="error")

    async def _handle_validate_ap(self) -> None:
        if self._selected_report_kind != "proposals" or not self._selected_report_id:
            self._set_status("Selecione uma proposta AP-* na aba Relatórios.", severity="warning")
            return
        try:
            job = await self.client.validate_proposal_sandbox(self._selected_report_id)
            self._set_status(f"Validação em sandbox enfileirada: {job['id']}.")
            await self._refresh_jobs()
            self._watch_job(job["id"])
        except QAClientError as error:
            self._set_status(str(error), severity="error")

    async def _handle_apply_ap(self) -> None:
        if self._selected_report_kind != "proposals" or not self._selected_report_id:
            self._set_status("Selecione uma proposta AP-* na aba Relatórios.", severity="warning")
            return
        decider = self.query_one("#in-decider", Input).value.strip() or "operador"
        note = self.query_one("#in-note", Input).value.strip()
        try:
            res = await self.client.apply_proposal(
                self._selected_report_id,
                decided_by=decider,
                note=note,
                token=self._current_token(),
            )
            self._set_status(f"Diff aplicado em {res.get('target_file')} ({res.get('method')}).")
        except QAClientError as error:
            self._set_status(str(error), severity="error")
