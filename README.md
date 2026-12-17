# Steam Backlog Concierge (Google ADK + Gemini)

> **Concierge Agent Track — AI L200 Capstone Project**

## Problem & Solution

- **Problem**: I own too many games on Steam and I am not sure what to play next—especially with a busy schedule and a habit of defaulting to the same familiar genres.
- **Solution**: **Steam Backlog Concierge** is an automated multi-agent Concierge Agent built with **Google Agent Development Kit (ADK)** and **Gemini**. It inspects your owned Steam library, recalls your taste and recent genre fatigue from persistent semantic memory, matches games to your realistic weekday/weekend schedule and energy level, self-evaluates every recommendation before showing it to you, and requires explicit Human-in-the-Loop approval before destructive backlog actions.

> **Safe Public Demo by Default**: Runs out of the box against a realistic 24-game **synthetic Steam catalog** with zero personal account data or hardcoded API keys. When running locally for your own library, switch `STEAM_DATA_MODE=live` and supply credentials securely via Google Cloud Secret Manager or `.env`.

---

## Multi-Agent Architecture

```mermaid
flowchart TD
    User[Player Query] --> Guard[SecurityAndPolicyPlugin<br/>Prompt Injection + Model Armor + PII Scrub]
    Guard --> Obs[AgentOpsObservabilityPlugin<br/>Intent/Outcome JSON Logs + OTel Spans]
    Obs --> Coord[steam_concierge_coordinator<br/>gemini-2.5-flash]

    Coord -->|Recommendations & Weekly Plans| Seq[recommendation_workflow<br/>SequentialAgent]
    Coord -->|Feedback, Shelves & Cleanup| Act[backlog_action_agent<br/>gemini-2.5-flash]

    subgraph Seq [recommendation_workflow]
        direction TB
        Par[context_gathering_stage<br/>ParallelAgent]
        Par --> Lib[library_inventory_agent<br/>gemini-2.5-flash]
        Par --> Taste[taste_novelty_agent<br/>gemini-2.5-flash]
        Lib --> Loop[plan_and_critique_loop<br/>LoopAgent max=2]
        Taste --> Loop
        subgraph Loop [Self-Evaluation Refinement Loop]
            Plan[schedule_planner_agent<br/>gemini-2.5-pro] --> Critic[recommendation_critic_agent<br/>gemini-2.5-flash]
            Critic -.->|Revise on blocking defects| Plan
        end
        Loop -->|Approved| Pres[concierge_presenter_agent<br/>gemini-2.5-flash]
    end

    Act -->|Bulk Archive / Reset Memory| HITL[ADK ToolContext.request_confirmation<br/>Human-in-the-Loop Gate]
    Coord -.->|Async Background Task| Mem[AsyncMemoryConsolidator<br/>PII Redact -> SQLite Vector / Vertex Memory Bank]
```

---

## AgentOps Rubric Coverage

| Category | Capability | Implementation |
| --- | --- | --- |
| **1. Tool & Interface Design** | Comprehensive Tool Docstrings | Complete Google-style docstrings covering purpose, usage rules, parameter ranges, return schemas, and recovery errors across `steam_concierge/tools/`. |
| | Descriptive Naming | Specific verb-noun tools (`fetch_steam_library_catalog`, `filter_backlog_games_by_schedule_and_mood`, `inspect_steam_game_session_profile`, `search_player_taste_and_fatigue_memory`, `calculate_genre_novelty_and_variety_scores`, `record_completed_play_session_feedback`, `schedule_weekly_game_play_blocks`, `update_backlog_game_priority_tier`, `bulk_archive_stale_backlog_games`, `reset_player_taste_memory_profile`). |
| | Explicit JSON Schemas | Strict Pydantic v2 input/output schemas (`ConfigDict(extra="forbid")`) in `steam_concierge/schemas.py`, `output_schema=WeeklyPlayPlanOutput` on the planner, and `export_tool_json_schemas()`. |
| | Guided Error Handling | Every tool returns structured `ToolErrorPayload` objects with `error_code`, `recovery_instructions`, and `valid_options` plus ADK `ReflectAndRetryToolPlugin`. |
| **2. Context & Memory** | Robust System Instructions | Constitutional prompts for all 7 agents in `steam_concierge/prompts.py`. |
| | History Compaction | ADK `App(events_compaction_config=EventsCompactionConfig(...))` backed by `LlmEventSummarizer` + optional `ContextCacheConfig`. |
| | Persistent Session State | ADK `DatabaseSessionService` (`sqlite+aiosqlite` locally / Cloud SQL in GCP) + persistent SQLite semantic vector store (`PersistentSqliteVectorMemoryService`) with `VertexAiMemoryBankService` factory. |
| | Async Memory Operations | Non-blocking `asyncio.create_task` background consolidation in `steam_concierge/memory/async_consolidator.py` triggered after turns and session feedback. |
| **3. Orchestration & Logic** | Multi-Agent Patterns | Coordinator (`LlmAgent`) -> `SequentialAgent` -> `ParallelAgent` + `LoopAgent` (planner/critic) + presenter + specialist `backlog_action_agent`. |
| | Strategic Model Routing | `ModelRouter` in `steam_concierge/config.py` routes fast retrieval, triage, critique, actions, and compaction to `gemini-2.5-flash` while reserving `gemini-2.5-pro` for multi-constraint schedule reasoning. |
| | Guardrails & Policy Plugins | `SecurityAndPolicyPlugin(BasePlugin)` (prompt-injection defense, optional GCP Model Armor hook, PII scrubbing, output leak scan, tool batch caps), `ReflectAndRetryToolPlugin`, and self-eval `recommendation_critic_agent`. |
| | Human-in-the-Loop Hooks | Native ADK `ToolContext.request_confirmation(...)` with `ResumabilityConfig(is_resumable=True)` gating `bulk_archive_stale_backlog_games` and `reset_player_taste_memory_profile`. |
| **4. Observability & Tracing** | Structured JSON Logging | `structlog` emitting Cloud Logging–compatible single-line JSON with active PII scrubbing and trace correlation (`steam_concierge/observability/logging.py`). |
| | Intent vs. Outcome Capture | `AgentOpsObservabilityPlugin` records paired `phase="intent"` (pre-execution) and `phase="outcome"` (post-execution/error) logs linked by `correlation_id`. |
| | Distributed Tracing | OpenTelemetry spans across invocation, agent, model, tool, guardrail, and memory phases with GCP Cloud Trace / Console exporters (`steam_concierge/observability/tracing.py`). |
| | PII Redaction | `PiiRedactor` with optional Google Cloud DLP + deterministic local regex scrubbing for emails, SteamID64, API keys, tokens, phones, SSNs, and IPs. |
| **5. Infrastructure & CI/CD** | Automated Evaluation Suites | Golden ADK evalset (`evals/steam_concierge.evalset.json`), `evals/test_config.json`, `evals/run_evals.py` (`AgentEvaluator.evaluate`), full `pytest` suite, and `.github/workflows/ci.yml`. |
| | Infrastructure as Code | Terraform stack in `infra/terraform/` (APIs, least-privilege IAM, Artifact Registry, Secret Manager, GCS, Cloud Run v2) + `adk deploy cloud_run` & `adk deploy agent_engine` scripts. |
| | Secure Secret Management | `SecretProvider` (`steam_concierge/secrets.py`) using Google Cloud Secret Manager with fail-closed staging/production behavior and zero hardcoded keys. |

---

## Quickstart (Local Development)

### 1. Clone and install
```bash
git clone <your-public-repo-url>
cd steam-backlog-concierge
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### 2. Configure environment
```bash
cp .env.example .env
# Edit .env and add your GOOGLE_API_KEY (or set GOOGLE_GENAI_USE_VERTEXAI=TRUE + GOOGLE_CLOUD_PROJECT)
```

### 3. Run the ADK Web UI locally (binds to `127.0.0.1`)
```bash
make dev-ui
# Open http://127.0.0.1:8000 and select "steam_concierge"
```

### 4. Or run a single turn from the CLI
```bash
python -m steam_concierge.runner \
  "I have 35 minutes on weeknights with low energy and 90 minutes Saturday. I'm tired of roguelikes—what owned Steam games should I play?"
```

### 5. Optional: Connect your real Steam library locally
Keep your Steam profile's "Game details" public, store your key in Secret Manager (recommended) or `.env`, and set:
```bash
STEAM_DATA_MODE=live
STEAM_WEB_API_KEY=<your-key>
STEAM_DEFAULT_USER_ID=<your-17-digit-steamid64>
```
Your SteamID64 and API key are automatically redacted from logs, traces, and persisted memory.

---

## Testing & Evaluations

```bash
# Lint & security static checks
make lint

# Run unit & integration test suite (no paid API key required)
make test

# Validate golden ADK evalset contracts offline
make eval-offline

# Run live ADK AgentEvaluator against Gemini (requires GOOGLE_API_KEY or Vertex AI)
make eval-live
# Or via ADK CLI:
adk eval steam_concierge evals/steam_concierge.evalset.json --config_file_path=evals/test_config.json --print_detailed_results
```

---

## Deployment (Terraform & ADK CLI)

### Provision Google Cloud resources with Terraform
```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
# Populate terraform.tfvars with your project_id and container_image
terraform init
terraform plan
terraform apply
```

### Deploy via ADK CLI
```bash
# Cloud Run (with ADK Web UI + OpenTelemetry to Cloud Trace)
GOOGLE_CLOUD_PROJECT=your-gcp-project ./infra/scripts/deploy_cloud_run.sh

# Vertex AI Agent Engine
GOOGLE_CLOUD_PROJECT=your-gcp-project ./infra/scripts/deploy_agent_engine.sh
```
