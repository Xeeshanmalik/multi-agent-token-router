# M5 shared interfaces and implementation boundaries

User authorized the next milestone after merged M4 PR22. Base is merged main92c24da.
This is M5 one-click experience, not M6 evaluation/routing or M7 fanout. Live acceptance from
M4/M3/PhaseB remains pending. Implementation go does not approve paid/live calls, model
weights, images, global installs or persistent OS/service changes.

All shared records/ports import from agentstack.contracts. Coordinator owns contracts/private
records, existing modules, CLI/config/telemetry schemas, runtime facade, open/up wiring,
package initialization, dependencies, shared docs/tests, integration and independent review.
No agent changes another owner's files or shared declarations without coordinator approval.
No new CLI flags or config keys are planned. Telemetry remains v3. Existing unavailable
metrics remain explicitly unknown. Additional collection/baseline configuration would be a
separate scope/schema choice; this implementation retains the existing evidence model.

## Exclusive ownership

- B1: src/agentstack/onboarding/{init.py,init_*.py,launchers.py,launcher_*.py}; tests/unit and
  integration/test_m5_init_*.py and test_m5_launcher_*.py.
- B2: src/agentstack/surfaces/{shell.py,shell_*.py,mcp.py,mcp_*.py}; unit/integration tests
  test_m5_shell_*.py and test_m5_mcp_*.py.
- B3: src/agentstack/reporting/{stats.py,stats_*.py,dashboard.py,dashboard_*.py}; unit/integration
  tests test_m5_stats_*.py and test_m5_dashboard_*.py.
- All other files, including package __init__.py, belong to coordinator.

## Entry points and dependencies

B1 ProjectInitializer() in onboarding.init implements Initializer:
plan(root:Path,*,verify:str|None=None)->InitPlan; apply(plan:InitPlan)->InitResult.
LauncherInstaller() in onboarding.launchers has plan(root:Path,*,command:str='agentstack')
->InitPlan; apply(plan:InitPlan)->InitResult. Generated launchers go only in the project-local
.agentstack/launchers/{macos-quick-action.sh,raycast-agentstack.sh}; no OS registration.

B2 surfaces.shell.run_shell(service:SurfaceService,*,console:rich.console.Console|None=None,
read:Callable[[str],str]|None=None)->None. surfaces.mcp.serve_stdio(service:SurfaceService,
*,input:TextIO|None=None,output:TextIO|None=None,errors:TextIO|None=None)->None.
Both use the injected facade only, with no hidden imports of runtime/backend/adapter code.
SurfaceService.call(request,*,approve:SurfaceApproval,progress:SurfaceProgress)->SurfaceResponse.
The coordinator supplies terminal vs MCP egress policy via separate facade instances; tool
arguments cannot select a trusted channel, repository root, verification command or budget.

B3 reporting.stats.TelemetryStats(db_path:Path,*,budgets:Mapping[AgentName,float]|None=None,
baseline_model_id:str|None=None,now:Callable[[],datetime]|None=None) implements
StatsService.report(since:str='7d')->StatsReport. reporting.stats.render_stats(report)->str.
reporting.dashboard.Dashboard(stats:StatsService,*,port:int=8765,default_since:str='7d') exposes serve()->None and
build_server()->http.server.HTTPServer (for controlled tests). Host is fixed127.0.0.1;
port0 is allowed for temporary tests. Coordinator calls serve for stats --web.

B1/B2/B3 use fakes until coordinator dependencies are available; no placeholder production
services and no skipped required real integration tests. Existing frozen records/ports have
executable authoritative annotations. No new dependency is needed (stdlib, existing Rich,
Pydantic, Typer/HTTPX). Never install tools or call actual model/agent CLIs for tests.

## Onboarding invariants

InitPlan is a pure, bounded, reviewable plan. Supported files only: agentstack.yaml, AGENTS.md,
CLAUDE.md, GEMINI.md, .mcp.json, .gitignore, and the two generated launchers. Existing unrelated
content/settings are preserved. Managed AGENTS sections have deterministic begin/end markers;
malformed/duplicate markers fail safely. CLAUDE.md/GEMINI.md link relatively to AGENTS.md only
when absent; existing content or foreign links are preserved/refused safely, never replaced.
Claude project MCP JSON uses the verified actual mcpServers.director envelope with stdio
command agentstack,args[mcp], preserving other servers/keys and rejecting foreign director
ownership conflicts. Spec's shorthand object is not written as invalid Claude config.

Detection reads bounded manifest metadata only; no project imports/hooks/package scripts or
commands execute. Existing valid config/verify is retained. Fresh config includes only a
confirmed verify string. Coordinator prompts to confirm/select verify before applying changes.
Apply revalidates the full composed plan, hashes/type/ownership/current bytes under an
interprocess lock, and uses nofollow anchored directory FDs. Publish each file atomically;
preflight all conflicts before writes. Refuse stale plans, path escapes, special files and
symlinked parents. Explicit partial filesystem failures are errors; never claim an atomic
multi-file transaction or destroy unrelated work to roll back. Idempotent reruns write nothing.
Creating .agentstack is local metadata, not a model/service start or global trust approval.

Launchers quote folder/executable paths safely, reject unsupported/multiple selection clearly,
use argv-preserving shell quoting, call agentstack open on exactly the selected folder, and
contain Finder/Automator/Raycast setup comments. Do not actually install/register/run them.

## Terminal, stdio and approval

Shell accepts plain tasks, optional leading @agent, and /help,/exit,/route <task>, /readonly
<task>, /status [id], /brief <id>, /merge <id>, /stats [window]. No arbitrary shell execution.
Show route/agent/reasons/reservation quote and bounded progress with Rich, without copying
AGENTS.md, raw transcripts or secrets. Approval callback displays runtime action+cost with
default decline; no remembered blanket approvals across requests. EOF/Ctrl-C shut down cleanly.
Coordinator installs SIGTERM/interrupt cleanup for active stdio work; no detached cloud work.

MCP stdio is newline-delimited UTF8 JSON-RPC2.0, stdout protocol only. Implement initialize,
notifications/initialized,ping,tools/list,tools/call; six tool names route,delegate,status,
brief,merge,stats, from spec. No MCP HTTP server, SDK install, sampling/tasks/auth/global
config changes. Support2025-11-25 plus2025-06-18/2024-11-05 where compatible; negotiate only
implemented features. Validate IDs/types/params, forbid extra authority-bearing arguments,
bound messages/output/request count and safe errors without raw validation input. No tool
execution before initialized. All tool inputs are untrusted; annotations are advisory.
Form elicitation is allowed only if client advertised support. Ask one boolean approved,
with runtime-generated action and cost; require matching requestID, action accept and literal
true. Decline/cancel/timeout/EOF/malformed/unsupported capability fail closed. Tool inputs
such as approved/yes/verify/max_usd cannot bypass runtime consent. Approval responses belong
to the current call only. Methoderrors are JSONRPCerrors; tool execution errors use isError.
Sequential calls are acceptable; no advertised concurrency/background task capability.
Matching active request cancellation, EOF and bounded-input overflow signal cooperative
runtime cancellation immediately. Native process/verification groups and local-client gate
waits honor the signal; cancellation cannot emit a late successful tool result. A custom
injected service must cooperate with the request cancellation scope to interrupt its work.
Output uses one serialized daemon writer and at most one pending bounded frame, with a
five-second total send budget and cooperative cancellation waits. Backpressure never holds
the reader's state lock. Abandonment permits caller-thread cleanup and starts no subsequent
write or flush; an OS write already in progress cannot be safely retracted. Caller-owned
stdio streams are not closed. Unstarted budget tickets are settled on preparation failure.

Coordinator facade reuses existing runtime authorization/budget/privacy/worktree/merge
checks and closes clients in finally. MCP outputs are an external egress boundary: local-only
or uncertain task briefs/results must not leak to the client. Terminal rendering can display
user-local state, with recognized secrets redacted. No raw provider session IDs in any view.

## Stats and dashboard semantics

Stats aggregates tasks CREATED within since (positive Nh/Nd) and ALL attempts for those tasks.
Solved means passed/merged. Local share is local attempts/all attempts; escalation rate is
tasks with escalations/tasks. No denominator => unavailable. Known spend remains explicitly
partial if any unknown costs; total tokens need every corresponding input/output count;
empty/no-calls can be explicit zero. Cost/solved is unavailable if unknown costs or no solved.
Provider configured daily caps are labeled daily limits, not remaining headroom for a7d window.
Unrecorded latency, goldens-based accuracy/over-routing and L2/L3 shadow agreement are unknown,
not derived from end-to-end task duration or inferred from outcomes. Estimated all-Claude
baseline requires an explicit exact priced model and fully known input/output counts; no
alias/default/model assumption or savings claim without that evidence. Label estimates.
Preserve M4 recorded comparisons/evidence, unknown statuses and fake-only no-live notice.

Reads use Database.read / metadata-only validated stores, no creation/migration/probes/calls.
Corruption raises safe bounded errors, never silently drops records or displays raw payloads.
No task text, summaries, paths, session IDs or transcripts enter StatsReport or dashboard.
Dashboard GET / and /api/stats?since=7d only; no mutations. Fixed loopback bind, strict
Host/Origin checks, no wildcard CORS, no external assets or reflected unescaped HTML.
Bound request/query/header/body sizes and responses, close connections on errors, shut down
and close listening sockets on Ctrl-C. Tests use temporary DBs and loopback only.

## References and evidence

Installed Claude2.1.346 --version and claude mcp --help were checked2026-12-12; these read-only
probes did not start a model/task or modify client configuration. Protocol/Claude config
references: https://modelcontextprotocol.io/specification/2025-11-25/basic/transports,
https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle,
https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation,
https://modelcontextprotocol.io/specification/2025-11-25/server/tools,
https://code.claude.com/docs/en/mcp. All implementation/tests remain offline/fake only.
