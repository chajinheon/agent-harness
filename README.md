# Agent Harness

A constitutional enforcement and safety gating framework for AI agent sessions.

Agent Harness sits between you and your AI agent, enforcing policies before any action executes. It prevents dangerous operations, blocks secret exposure, enforces task decomposition, and eliminates false completion claims.

## Features

### Gate-Based Safety System

- **Gate 0 — Constitutional Lock**: Forces agent to read memory and constitution before any action
- **Gate 1 — Secrets Protection**: Blocks access to .env, API keys, credentials, and private files
- **Gate 3 — Red Lane**: Blocks dangerous commands (git push, rm -rf, deployments, kubectl)
- **Gate 4 — Decomposition Required**: Non-trivial tasks must have structured plans
- **Gate B — Fan-out Enforcement**: ≥2 independent subtasks → must spawn parallel subagents
- **Gate C — Independent Verification**: Subtasks marked `needs_verification` require separate verifier agent
- **Gate D — DoD Completion**: Evidence artifacts required before allowing session finish

### False-Done Prevention

Agent Harness prevents the most common AI agent failure: claiming completion without evidence.

- Tracks file writes, test runs, and verification events
- Blocks `finish` if no evidence artifacts exist
- Requires independent review before completion
- Detects stuck loops and forces escalation

### Bilingual NLP

Built-in Korean and English natural language processing for:
- Task complexity classification
- Project detection from natural language
- Completion claim detection

## Architecture

```
User Request
    ↓
[PreToolUse Hook] → Gate 0, 1, 3, 4 checks
    ↓
[AI Agent Execution]
    ↓
[PostToolUse Hook] → Event logging, state tracking
    ↓
[Stop Hook] → Gate B, C, D checks, DoD verification
    ↓
Completion (only if all gates pass)
```

## Installation

1. Copy the harness files to your agent's hook directory
2. Configure `config.yaml` with your protected paths and patterns
3. Register hooks with your AI agent platform

### Configuration

Edit `config.yaml`:

```yaml
secrets:
  patterns:
    - "*.env"
    - "**/.env"
    - "*.pem"
  query_blocklist:
    - "API_KEY"
    - "SECRET"
    - "PASSWORD"

red_lane:
  blocked_commands:
    - "git push"
    - "rm -rf"
    - "vercel --prod"
  protected_paths:
    - "/path/to/protected/project/**"

stop_gate:
  completion_claims_en:
    - "completed"
    - "finished"
    - "all done"
```

## Usage

### Task Planning (Gate 4)

For non-trivial tasks, create `docs/plans/task.md` with a HARNESS:PLAN block:

```markdown
<!-- HARNESS:PLAN v4 -->
goal_id: my-feature
goal: Implement user authentication
complexity: non-trivial

- id: T1
  desc: Design auth schema
  needs_verification: true
  requires_artifact: true
  evidence_artifact: docs/auth-schema.png

- id: T2
  desc: Implement login endpoint
  deps: [T1]

- id: T3
  desc: Write integration tests
  deps: [T2]
  needs_verification: true
<!-- /HARNESS:PLAN -->
```

### Project Detection

Register your projects in `project_detector.py`:

```python
PROJECTS = [
    ProjectProfile(
        focus_id="Focus #1",
        name="my-app",
        path="/path/to/my-app/",
        description_kr="내 앱 설명",
        keywords={
            "myapp": 0.9, "my-app": 0.9,
            "앱": 0.7, "app": 0.7,
        },
        patterns=[
            r"(?:myapp|my-app).*?(?:수정|fix)",
        ],
        aliases=["ma"],
    ),
]
```

## Hooks

### preflight.py (PreToolUse)

Intercepts all tool calls before execution:
- Checks constitutional lock (Gate 0)
- Blocks secret access (Gate 1)
- Blocks dangerous commands (Gate 3)
- Enforces task decomposition (Gate 4)
- Self-protection (blocks harness modification)

### preinvoke.py (PreInvocation)

Injects constitutional reminders before each model call:
- Forces skill loading based on task keywords
- Reminds agent of active gates

### postcheck.py (PostToolUse)

Logs tool execution events:
- Tracks file writes
- Tracks evidence artifacts
- Manages orchestration state

### stop_gate.py (Stop/Finish)

Enforces Definition-of-Done:
- Checks incomplete tasks (Gate D)
- Enforces fan-out (Gate B)
- Requires independent verification (Gate C)
- Blocks false completion claims

## Environment Variables

- `AG_HARNESS_STATE`: Path to state directory (default: `./state`)

## Requirements

- Python 3.8+
- No external dependencies (pure stdlib)

## License

MIT

## Author

Built by a 17-year-old high school student managing multiple school operation programs while learning AI agent safety and orchestration.

## Contributing

Contributions welcome! This framework is actively used in production and continuously improved.
