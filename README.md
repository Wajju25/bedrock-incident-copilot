# Bedrock Incident Copilot

An LLM-powered incident response copilot on AWS. When a CloudWatch alarm fires, an event-driven pipeline gathers the context an on-call engineer would gather by hand — recent error logs, alarm history, and deployment activity — sends it to Claude on Amazon Bedrock, and produces a structured incident summary with a probable cause, impacted resources, and suggested runbook steps. The summary is posted to Slack and stored in DynamoDB, and a small CLI answers follow-up questions about past incidents.

The goal isn't to replace an on-call engineer. It's to hand them a grounded first hypothesis and a starting runbook in the first minute of an incident, instead of the twentieth.

## Architecture

```mermaid
flowchart LR
    A["CloudWatch alarm<br/>state change"] --> B["EventBridge rule<br/>(state = ALARM)"]
    B --> C["Step Functions<br/>incident-triage"]
    C --> D["Collector Lambda<br/>Logs Insights, alarm history,<br/>ECS/EKS deploy context"]
    D --> E["Triage Lambda"]
    E --> F["Amazon Bedrock<br/>Claude via Converse API"]
    E --> G["Slack<br/>incoming webhook"]
    E --> H[("DynamoDB<br/>incident history<br/>GSI: service + date")]
    I["CLI: incident-ask"] --> H
    I --> F
```

Component summary:

| Component | Purpose |
| --- | --- |
| EventBridge rule | Matches `CloudWatch Alarm State Change` events where the new state is `ALARM`, optionally filtered by alarm-name prefix |
| Step Functions | Orchestrates collect-then-triage with retries, timeouts, and a degraded path when collection fails |
| Collector Lambda | Gathers evidence: Logs Insights query, `DescribeAlarmHistory`, ECS `DescribeServices`, EKS `DescribeCluster` |
| Triage Lambda | Assembles the prompt, calls Bedrock Converse with a forced tool call, posts to Slack, writes to DynamoDB |
| DynamoDB | Incident history table with a `service-date-index` GSI for time-windowed queries per service |
| CLI (`incident-ask`) | Retrieval-augmented Q&A over past incidents: DynamoDB retrieval plus a Bedrock Converse call |

## How the Enrichment Pipeline Works

The EventBridge rule starts a Step Functions execution with the raw alarm event as input. The workflow has two task states:

1. **CollectContext.** The collector Lambda normalizes the alarm event (name, state, reason, metric, dimensions, derived service name) and gathers three evidence sources in a fail-soft manner:
   - **Recent error logs** — a CloudWatch Logs Insights query over the configured log groups, filtered to error-shaped lines within the lookback window, polled until completion or a hard timeout.
   - **Alarm history** — the last ten state transitions from `DescribeAlarmHistory`, which lets the model distinguish a flapping alarm from a fresh failure.
   - **Deployment activity** — ECS service deployments and service events (rollout state, task definition, timestamps), plus basic EKS cluster health when configured. A deployment that landed minutes before the alarm is the single most useful triage signal.

   Any source that fails is recorded in `collection_errors` and the pipeline continues with partial context. The prompt explicitly tells the model about missing sources so it lowers its confidence accordingly.

2. **TriageIncident.** The triage Lambda builds the prompt, calls Bedrock, normalizes the response, writes the incident record to DynamoDB, and posts a Block Kit summary to Slack. The Slack post is best effort — a webhook outage never loses the incident record. If the collector state fails outright, a `Pass` state forwards the raw alarm event and the triage Lambda gathers whatever context it can inline.

The service name drives both the ECS lookup and the DynamoDB partition. It's derived in priority order from a service dimension on the metric, a `service=<name>` token in the alarm description, or the leading token of the alarm name.

## Prompt Design

All prompt text lives in [`src/shared/prompts.py`](src/shared/prompts.py) as constants — nothing is scattered through handler code.

**System prompt.** The system prompt defines the assistant's role and six hard rules: ground every conclusion in the provided evidence, never invent resources or log lines, lower confidence and flag `needs_human_review` when the evidence is thin, never reproduce secrets or personal data from log excerpts, write runbook steps a responder can execute verbatim, and always respond through the tool. A single compact few-shot example anchors severity calibration and the expected specificity of runbook steps.

**Structured output via tool use.** Rather than asking for JSON in prose and hoping, the Converse call defines a single tool (`record_incident_analysis`) whose input schema is the response contract — `summary`, `severity` (enum), `probable_cause`, `confidence` (enum), `impacted_resources`, `runbook_steps`, and `needs_human_review` — and forces it with `toolChoice`. The Converse API then returns the analysis as a parsed `toolUse` block, not free text.

**Robust parsing with a fallback.** If the model ever answers in text anyway, the wrapper scans the text for the first balanced, parseable JSON object before giving up. A normalization pass then repairs partial output: invalid severities fall back to `SEV3`, invalid confidence falls back to `low`, and list fields are coerced to safe shapes. Malformed responses fail loudly rather than producing an empty incident.

**Prompt assembly.** The user message is built from labeled sections (alarm, alarm history, error logs, deployments, collection warnings), each independently truncated so one noisy source — usually logs — can't crowd out the others.

## Guardrails

- **Output token cap.** Every Converse call sets `maxTokens` (default 1,500 for triage, 1,024 for the CLI), so a single incident has a bounded worst-case output cost.
- **Input budget.** The wrapper refuses to send prompts above a configurable character budget (default 120,000 chars, roughly 30K tokens) and truncates each evidence section well before that. Oversized context raises `ContextTooLargeError` instead of quietly running up a bill.
- **Usage logging.** Input, output, and total token counts are logged per call, so cost per incident is observable in CloudWatch.
- **Bounded retries.** Throttling and transient Bedrock errors are retried with exponential backoff and jitter, capped at a fixed attempt count; botocore's own retries are disabled so backoff behavior lives in one place. Step Functions adds one outer retry for exhausted throttling.
- **Bounded invocation rate.** The pipeline runs once per alarm state transition into `ALARM`, not per datapoint, and the EventBridge rule can be narrowed with an alarm-name prefix.
- **PII note.** Log excerpts can contain user data. The system prompt forbids reproducing secrets, tokens, and personal data in the analysis, and the summary the model produces — not the raw logs — is what reaches Slack and DynamoDB. Raw log rows do pass through the model prompt, so treat the deployment region and model choice according to your data-handling requirements, and scope the collector's log groups to services whose logs are appropriate to process.
- **Least-privilege IAM.** `bedrock:InvokeModel` is scoped to the configured model or inference profile ARN, DynamoDB access is write-only for the triage role, the Slack webhook is an SSM SecureString readable by exactly one role, and Logs Insights access is scoped to the configured log groups.

## Repository Layout

```
├── src/
│   ├── functions/
│   │   ├── collector/handler.py    # context gathering (logs, history, deployments)
│   │   └── triage/handler.py       # prompt -> Bedrock -> Slack -> DynamoDB
│   ├── shared/
│   │   ├── bedrock.py              # Converse wrapper: retries, guards, parsing
│   │   ├── config.py               # env-driven settings, model id lives here
│   │   ├── logs.py                 # Logs Insights query with polling
│   │   ├── prompts.py              # system prompt, few-shot, tool schema
│   │   ├── slack.py                # webhook fetch (SSM) + Block Kit rendering
│   │   └── store.py                # DynamoDB incident store
│   └── cli/ask.py                  # follow-up Q&A over past incidents
├── statemachine/incident-triage.asl.json
├── infra/                          # Terraform: EventBridge, SFN, Lambda, DynamoDB, IAM, SSM
├── tests/                          # pytest: moto DynamoDB + stubbed Bedrock responses
└── examples/                       # sample alarm event and example incident record
```

## Deployment

Prerequisites:

- Terraform >= 1.6 and an AWS account with credentials configured
- Python 3.12 for local development and the CLI
- Bedrock model access enabled for the chosen Claude model in the deployment region (AWS Console, Bedrock, Model access) — confirm the exact model or inference profile id available to your account with `aws bedrock list-foundation-models` and `aws bedrock list-inference-profiles`
- A Slack incoming webhook URL

Deploy:

```bash
git clone https://github.com/<your-username>/bedrock-incident-copilot.git
cd bedrock-incident-copilot

# Optional: run checks locally first
make install
make lint test

# Deploy the stack
cd infra
terraform init
terraform apply \
  -var 'slack_webhook_url=https://hooks.slack.com/services/T000/B000/XXXX' \
  -var 'bedrock_model_id=anthropic.claude-sonnet-4-5' \
  -var 'log_group_names=["/ecs/payments-api"]' \
  -var 'ecs_cluster=prod'
```

Terraform packages `src/` into the Lambda artifact automatically. To exercise the pipeline without waiting for a real alarm, start an execution directly:

```bash
aws stepfunctions start-execution \
  --state-machine-arn "$(terraform output -raw state_machine_arn)" \
  --input file://../examples/alarm-event.json
```

## Configuration

Terraform variables (see [`infra/variables.tf`](infra/variables.tf) for the full list):

| Variable | Default | Purpose |
| --- | --- | --- |
| `bedrock_model_id` | `anthropic.claude-sonnet-4-5` | Foundation model id or cross-region inference profile id (for example `us.anthropic.claude-sonnet-4-5`); IAM scoping adapts to either form |
| `slack_webhook_url` | — | Slack incoming webhook, stored as an SSM SecureString |
| `log_group_names` | `[]` | Log groups the collector queries with Logs Insights |
| `ecs_cluster` / `eks_cluster` | `""` | Enable ECS/EKS deployment-context collection |
| `alarm_name_prefix` | `""` | Restrict the EventBridge rule to matching alarms |
| `lookback_minutes` | `60` | Evidence window for logs and history |
| `bedrock_max_tokens` | `1500` | Output token cap per triage call |
| `bedrock_max_input_chars` | `120000` | Prompt size guard |

Runtime environment variables consumed by the Lambdas map one-to-one onto these (`BEDROCK_MODEL_ID`, `INCIDENT_TABLE_NAME`, `SLACK_WEBHOOK_PARAM`, `LOG_GROUP_NAMES`, `ECS_CLUSTER`, `EKS_CLUSTER`, `LOOKBACK_MINUTES`, and friends). See [`src/shared/config.py`](src/shared/config.py).

## Asking Questions About Past Incidents

The CLI retrieves incident records from DynamoDB — via the `service-date-index` GSI when a service is given — and asks the model to answer strictly from those records:

```bash
make install

incident-ask "what happened with the payments service last week?" \
  --service payments-api --days 7 --table bedrock-incident-copilot-incidents

incident-ask "which incidents needed human review this month?" --days 30
```

The answer prompt carries the same grounding rules as triage: answer only from the retrieved records, cite incident ids, and say so when the records don't contain the answer.

## Testing

```bash
make install
make test          # pytest: prompt assembly, response parsing, retries, store, handler
make lint          # ruff check + format check
make tf-validate   # terraform fmt + validate
```

The suite runs entirely offline: DynamoDB is emulated with moto, and Bedrock responses are stubbed at the botocore layer, including tool-use output, text-fallback parsing, and throttling-retry behavior.

## License

MIT. See [LICENSE](LICENSE).
