# gds-idea-cdk-constructs

A repo for commonly used constructs in the team.

## WebApp

This simplifies the deployment of containerised applications in the gds-idea team infrastructure.
It is not designed to be used directly but it is a dependency managed by [gds-idea-app-kit](https://github.com/co-cddo/gds-idea-app-kit).
For instructions on usage please see the docs for gds-idea-app-kit.

## Tagging

`IdeaTags` applies the standard GDS IDEA tags (`Environment`, `ManagedBy`, `Repository`, `AppName` and optionally `Owner`) to every stack and resource in an app.
Values are validated on creation, so a placeholder such as `TBA`, a repository that is not a bare repo name, or a comma in an owner fails immediately.

```python
from gds_idea_cdk_constructs import IdeaTags

IdeaTags(
    environment=dep_config.environment,
    app_name=app_config.app_name,
    repository="gds-idea-app-example",
    owners=["Alice Example", "Bob Example"],  # optional, names not emails, joined with "+"
).apply(app)
```

## AgentCore

Deploys an [Amazon Bedrock AgentCore](https://docs.aws.amazon.com/bedrock/latest/userguide/agentcore.html) runtime with memory, permissions, and observability pre-configured. The built-in agent uses Strands Agent Framework.

### Quick start (zero-config)

Uses the built-in agent template with sensible defaults — no code to copy:

```python
from gds_idea_cdk_constructs.agent_core import AgentCore, AgentCoreProperties

AgentCore(
    app,
    "MyAgent",
    props=AgentCoreProperties(runtime_name="my-agent"),
)
```

### Built-in agent with custom settings

Configure the model, system prompt, and memory without writing agent code:

```python
from gds_idea_cdk_constructs.agent_core import (
    AgentCore,
    AgentCoreProperties,
    BuiltInAgent,
    ModelConfig,
    MemoryConfig,
)

AgentCore(
    app,
    "MyAgent",
    props=AgentCoreProperties(
        runtime_name="my-data-agent",
        agent=BuiltInAgent(
            model=ModelConfig(
                model_id="eu.anthropic.claude-sonnet-4-6",
                max_tokens=8000,
                budget_tokens=4000,
            ),
            system_prompt="You are a helpful data analyst.",
            log_level="DEBUG",
        ),
        memory=MemoryConfig(name="my-memory"),
    ),
)
```

To disable memory, pass `memory=None`.

### Custom agent code

For full control (adding tools, custom logic), use `CustomAgent`:

```python
from gds_idea_cdk_constructs.agent_core import (
    AgentCore,
    AgentCoreProperties,
    CustomAgent,
)

AgentCore(
    app,
    "MyAgent",
    props=AgentCoreProperties(
        runtime_name="my-agent",
        agent=CustomAgent(
            agent_code_directory="my_agent_code/",
            model_id="eu.anthropic.claude-sonnet-4-6",
            environment_variables={"MY_API_KEY": "secret"},
        ),
        memory=None,
    ),
)
```

Your directory must contain a `Dockerfile` and an `agent.py` entrypoint. The built-in `agent_template/` can be copied as a starting point.

AgentCore only runs arm64 images, but most CI runners are x86 with no arm64 emulator. The built-in template still builds there: its first stage downloads arm64 wheels on the build machine, and the final arm64 stage only copies files in. If your own `Dockerfile` has `RUN` lines in its final stage, build on an arm64 machine or set up QEMU in your CI.

Environment variable values can't contain newlines or other control characters, because AgentCore rejects them. Synth fails if one does. Encode such values (for example with `json.dumps`) and decode them in your agent.

The construct automatically injects these env vars into your container:

| Variable | When |
|---|---|
| `MODEL_ID` | Always |
| `REGION` | Always |
| `MEMORY_ID` | When `memory` is set |
| `GATEWAY_URLS` | When `gateway` is set |
| `GATEWAY_TARGETS` | When `gateway` is set |

### Conversations and `runtimeSessionId`

The built-in agent keeps one agent alive for the length of a conversation, instead of rebuilding it on every message. Its history is loaded from Memory on the first message, then kept in the container.

AgentCore routes requests to the same container only when they carry the same `runtimeSessionId`. **Callers must pass one**, and use the same value as the `session_id` in the payload:

```python
client.invoke_agent_runtime(
    agentRuntimeArn=runtime_arn,
    runtimeSessionId=session_id,  # at least 33 characters; a uuid4 string works
    payload=json.dumps({"prompt": prompt, "session_id": session_id}).encode(),
)
```

The agent rejects a request whose payload `session_id` is missing or differs from the `runtimeSessionId` with HTTP 422. boto3 raises this in the caller as `RuntimeClientError` ("Received error (422) from runtime"); the reason is in the agent's CloudWatch logs. This matters because boto3 makes up a new `runtimeSessionId` when you leave it out, so a forgotten ID would otherwise start a fresh, empty conversation on every message.

Things to know:

- **Warm versus cold history.** A warm container remembers earlier tool calls and their results. After a restart (15 minutes idle, 8 hours maximum) only the saved user and assistant text is reloaded, so the agent may repeat a tool call it already made.
- **Restart reloads a window, not everything.** After a restart only the newest `max_history` saved messages are loaded (default 20, about 10 turns). Older messages are still in Memory but are not given to the agent.
- **One turn at a time.** A second message in the same conversation waits for the first to finish.
- **Failed or abandoned turns.** If a turn fails, or the client disconnects mid-reply, the agent is dropped and rebuilt from Memory on the next message.
- **A new `session_id`** in the same container starts a fresh agent with that conversation's history.
- **Memory is still written every turn**, so no conversation depends on a container staying alive.
- **Checking it works.** Logs show `Building agent | Session=...` when an agent is built. Later turns in the same conversation log only `Turn start | ... | Messages=N`, with N growing.

`CustomAgent` is unaffected: this behaviour lives in the built-in template.

### Using tools from a shared gateway

Tools live in one shared AgentCore Gateway, owned by a separate repository. This construct never creates a gateway: it looks one up and lets the agent use its tools.

```python
import aws_cdk as cdk

from gds_idea_cdk_constructs.agent_core import (
    AgentCore,
    AgentCoreProperties,
    GatewayConfig,
)

# Only the tools of the "gats" target: the agent keeps those tools, and the
# stack permits its role to call them on the gateway
AgentCore(
    app,
    "GatsAgent",
    props=AgentCoreProperties(
        runtime_name="gats_agent",
        gateway=GatewayConfig(gateways=["idea-data"], targets=["gats"]),
    ),
    env=cdk.Environment(account="123456789012", region="eu-west-2"),
)
```

`targets` is required. An agent is only ever permitted the targets it names, so a target added to the gateway later stays unavailable until you list it.

Tools are named `{target}___{tool}` (three underscores), so `targets=["gats"]` keeps every tool whose name starts with `gats___`.

What the construct does for you:

- Reads the gateway URL and ARN from `/gds-idea/gateways/{name}/url` and `/arn` at deploy time.
- Lets the runtime role call the gateway (`bedrock-agentcore:InvokeGateway`, on the exact gateway ARN).
- Passes `GATEWAY_URLS` and `GATEWAY_TARGETS` to the agent.
- Creates a Cedar policy in each gateway's policy engine that permits the runtime role to call your targets (see below).
- Checks your targets when the agent starts, so a typo fails the turn and names the missing target, instead of leaving the agent without tools.

#### What `targets` controls

| | Where | What it does |
|---|---|---|
| `targets=[...]` in the agent | The agent's own code | Keeps the agent's tool list short. A filter, not a security control. |
| The Cedar policy this construct creates | Each gateway's policy engine | Permits the runtime role to call the listed targets. Enforced by the gateway. |
| The gateway's own policies | The gateway repository | Decide which other callers (for example developers) may use which tools. |

The policy for an agent looks like this, and is named after `runtime_name`:

```
permit(
  principal == AgentCore::IamEntity::"arn:aws:sts::<account>:assumed-role/<runtime_name>-<region>",
  action in [AgentCore::Action::"gats"],
  resource == AgentCore::Gateway::"<gateway arn>"
);
```

A gateway that enforces its policies (the prod gateway does) shows a caller no tools unless a policy permits it. Without this policy the agent would fail at start-up with "The gateway has no tools for target(s)".

#### Things to know

- **Targets are checked twice, and not at synth.** The gateway's policy engine validates the policy against the gateway's tools when the stack deploys. When the agent is built, it also checks that every pinned target has at least one tool. If one has none (a typo, or a target renamed on the gateway), the turn fails with an error naming it, and the next turn tries again. Synth does not read the gateway's tool list, so it needs no AWS access and no `cdk.context.json` entry.
- **Deploy the gateway first.** The URL, ARN and policy engine ID come from SSM parameters the gateway repository publishes (`url`, `arn` and `policy-engine-id`). If they do not exist, the deploy fails.
- **If a gateway is recreated,** redeploy each agent that uses it, so it picks up the new URL and ARN and re-creates its policy in the new engine. A recreated policy engine loses every agent's policy.
- **The policy and the role share one name.** The role is named `{runtime_name}-{region}` (for example `gats_agent-eu-west-2`) and the policy permits exactly that role. Both come from `runtime_name`, so renaming it changes both together.
- **A change that forces the role to be replaced needs the role renamed first.** The role has a fixed name, and CloudFormation cannot create a replacement with the same name while the old one exists.
- **New gateway tools appear when the agent is next built:** a new conversation, or within 15 minutes (see below). Not instantly.
- **Semantic search.** If the gateway has semantic search on, it adds a built-in `x_amz_bedrock_agentcore_search` tool. Agents do not get it: it has no `target___` prefix, so the target filter drops it.
- **Target names are words joined by a single `_` or `-`** (`gats_kb`, `gats-assurance`; not `gats__kb` or `gats--assurance`), so they cannot be confused with the `___` separator.
- **Several gateways** can be listed in `gateways=[...]`. Each gets a policy naming all of `targets`, so list only targets that exist on every gateway you list.

#### How the connection is kept

The agent opens its gateway connections when it is built and closes them when it is replaced. Because one agent now lasts a whole conversation, it is also rebuilt every **15 minutes**, keeping its messages, so a connection that has quietly dropped does not stay broken.

- The turn that triggers a rebuild pays the reconnect time.
- A connection can also drop between rebuilds. Strands does not raise an error then: the model receives an error result from the tool (`Tool execution failed: ...`). The agent spots such a result on a gateway tool and rebuilds on the **next** message. The message where the drop happened still gets a poor answer. Errors a tool reports about its own work, such as bad SQL, do not trigger a rebuild. At most one of these rebuilds happens per minute.
- If the gateway cannot be reached during a rebuild, the agent carries on with its current connection and tries again after 60 seconds, so an unreachable gateway does not slow down every message.
- If the gateway cannot be reached when a conversation starts, that message fails with an error. The agent never silently runs without its tools.

#### Trying it out

To test against the dev gateway `gds-idea-mcp`, save this as `gateway_test_app.py`. It pins two of the gateway's three targets (`contracts`, `gats-assurance`), so you can see that the third (`service-assessments`) is filtered out.

```python
import aws_cdk as cdk
from gds_idea_cdk_constructs.agent_core import (
    AgentCore,
    AgentCoreProperties,
    GatewayConfig,
    MemoryConfig,
)

app = cdk.App()
AgentCore(
    app,
    "GatewayE2EAgentStack",
    props=AgentCoreProperties(
        runtime_name="gw_e2e_agent",
        memory=MemoryConfig(name="gw_e2e_agent_memory"),
        gateway=GatewayConfig(
            gateways=["gds-idea-mcp"],
            targets=["contracts", "gats-assurance"],
        ),
    ),
    env=cdk.Environment(account="<dev-account-id>", region="eu-west-2"),
)
app.synth()
```

Before you deploy:

- **The gateway's Cedar policy must permit the agent's role**, `arn:aws:sts::<account>:assumed-role/gw_e2e_agent-eu-west-2`. While the policy engine is in `LOG_ONLY` mode a missing permit is only logged. Under `ENFORCE` the agent would see no tools.
- **Give each agent its own memory name.** Memory names are unique per account and region, so the example sets `MemoryConfig(name="gw_e2e_agent_memory")` instead of using the default.

Deploy:

```bash
# If the CDK CLI cannot read your SSO profile, export its credentials first
eval "$(aws configure export-credentials --profile <dev-profile> --format env)"
unset AWS_PROFILE

cdk deploy --app "uv run python gateway_test_app.py"
```

Ask questions from the CLI, using the `RuntimeArn` stack output. Use the same ID for `--runtime-session-id` and the payload `session_id`, and reuse it to stay in one conversation:

```bash
ARN=<RuntimeArn output>
SID=$(uuidgen | tr 'A-Z' 'a-z')

ask() {
  aws bedrock-agentcore invoke-agent-runtime --region eu-west-2 \
    --agent-runtime-arn "$ARN" \
    --runtime-session-id "$SID" \
    --cli-binary-format raw-in-base64-out \
    --payload "{\"prompt\":\"$1\",\"session_id\":\"$SID\"}" \
    out.json >/dev/null && cat out.json; echo
}

ask "What tools do you have?"
ask "Use the contracts tools to list the available tables."
ask "Use the gats-assurance tools to list the available tables."
```

Or use **Test** on the runtime in the AgentCore console. The console picks its own runtime session ID, so take it from the `Invoke | ... | Session=...` line in the runtime's logs (`/aws/bedrock-agentcore/runtimes/<runtime-id>-DEFAULT`) and put it in the payload. The payload must be valid JSON (no trailing comma):

```json
{
  "prompt": "What tools do you have?",
  "session_id": "<console session ID>"
}
```

What to expect:

| Check | What you see |
|---|---|
| Tools | The agent lists only `contracts___*` and `gats-assurance___*` tools. |
| Tool calls | Questions are answered from real `read_sql` calls. |
| Agent reuse | `Building agent \| Session=...` appears once per conversation; later turns log `Turn start \| ... \| Messages=N` with N growing. |

Common errors:

| Error | Cause |
|---|---|
| `Memory with name ... already exists` on deploy | Another stack uses the same memory name. Set a unique `MemoryConfig(name=...)`, and wait for the rollback before redeploying. |
| `Received error (422) from runtime` | The payload `session_id` is missing or differs from the runtime session ID. |
| `Received error (400) from runtime` | The payload is not valid JSON. |
| `accountID is required when agentRuntimeArn is provided as agentId` | `--agent-runtime-arn` was given the runtime ID or a placeholder, not the full ARN. |

Delete the test agent when you are done:

```bash
cdk destroy --app "uv run python gateway_test_app.py"
```

This removes the runtime, its roles and its memory, including the saved conversations (the default `removal_policy` is `DESTROY`). Left behind: the runtime's CloudWatch log group, which AgentCore created outside the stack, and the container image in the CDK assets ECR repository. Delete the log group by hand if you don't want it. The gateway is not touched, because the construct only reads it. If you added a Cedar permit for the test role, remove it from the gateway repository too.

#### With `CustomAgent`

A custom agent gets the same environment variables and `InvokeGateway` permission, but connects itself:

| Variable | Value |
|---|---|
| `GATEWAY_URLS` | JSON list of MCP endpoint URLs |
| `GATEWAY_TARGETS` | JSON list of target names. Only set when you pin targets; absent means keep everything. |

Requests must be signed with SigV4 for the `bedrock-agentcore` service. The built-in agent template shows how (`agent_template/_gateway.py`).

### Configuration reference

#### `AgentCoreProperties`

| Property | Type | Default | Description |
|---|---|---|---|
| `runtime_name` | `str` | *(required)* | Unique name per account/region |
| `agent` | `BuiltInAgent \| CustomAgent` | `BuiltInAgent()` | Agent mode |
| `memory` | `MemoryConfig \| None` | `MemoryConfig()` | Memory config, or `None` to skip |
| `knowledge_base` | `KnowledgeBaseConfig \| None` | `None` | Optional KB attachment (auto-wires env vars + permissions) |
| `gateway` | `GatewayConfig \| None` | `None` | Optional shared-gateway attachment (auto-wires URL, permissions, env vars) |
| `description` | `str` | `"An AgentCore Runtime..."` | Runtime description |
| `platform` | `Platform` | `LINUX_ARM64` | Docker build target |
| `removal_policy` | `RemovalPolicy` | `DESTROY` | Removal policy for stateful resources |

#### `BuiltInAgent`

| Property | Type | Default | Description |
|---|---|---|---|
| `model` | `ModelConfig` | `ModelConfig()` | Model configuration |
| `system_prompt` | `str` | `""` | System prompt (overrides the default). Bundled into the agent's image as a file, so there is no length limit. Changing it rebuilds the image |
| `log_level` | `str` | `"INFO"` | Log level |

#### `ModelConfig`

| Property | Type | Default | Description |
|---|---|---|---|
| `model_id` | `str` | `"eu.anthropic.claude-sonnet-4-6"` | Bedrock model ID |
| `max_tokens` | `int` | `8000` | Max output tokens (thinking + reply) |
| `budget_tokens` | `int` | `4000` | Thinking budget for `"enabled"` (must be < max_tokens) |
| `thinking_enabled` | `bool` | `True` | Enable extended thinking |
| `thinking_type` | `str` | `"enabled"` | `"enabled"` thinks with a fixed `budget_tokens`; `"adaptive"` lets the model decide, guided by `effort`. Newer models (such as Claude Sonnet 5.5) reject `"enabled"`. |
| `effort` | `str` | `"medium"` | For `"adaptive"` only: `"low"`, `"medium"`, `"high"`, `"xhigh"` or `"max"` |
| `max_history` | `int` | `20` | Saved messages loaded from Memory when a conversation's agent is built |

#### `CustomAgent`

| Property | Type | Default | Description |
|---|---|---|---|
| `agent_code_directory` | `str` | *(required)* | Path to agent code + Dockerfile |
| `model_id` | `str` | `"eu.anthropic.claude-sonnet-4-6"` | Bedrock model ID |
| `environment_variables` | `dict` | `{}` | Extra env vars for your container |

#### `MemoryConfig`

| Property | Type | Default | Description |
|---|---|---|---|
| `name` | `str` | `"chat_session_store"` | Memory store name |
| `description` | `str` | `"Stores short-term..."` | Memory store description |

#### `GatewayConfig`

| Property | Type | Default | Description |
|---|---|---|---|
| `gateways` | `list[str]` | *(required)* | Gateway names, e.g. `["idea-data"]`. No default, so a renamed gateway cannot silently break agents. Lowercase letters, digits and hyphens. |
| `targets` | `list[str]` | *(required)* | Targets the agent may call, e.g. `["gats"]`. The agent keeps only their tools, and the stack permits its role to call them on each gateway. At least one is required. |

## Knowledge Base

Creates an [Amazon Bedrock Knowledge Base](https://docs.aws.amazon.com/bedrock/latest/userguide/knowledge-base.html) with S3 data source, vector storage, and automatic sync. Supports configurable chunking strategies, embedding models, and storage backends.

### Quick start (all defaults)

Deploys a Knowledge Base with Titan V2 embeddings, S3 Vectors storage, no chunking, and auto-sync enabled:

```python
from gds_idea_cdk_constructs import DeploymentConfig
from gds_idea_cdk_constructs.knowledge_base import KnowledgeBase

kb = KnowledgeBase(app, deployment_config=config, app_config="my-kb")
```

### Custom chunking and embedding

```python
from gds_idea_cdk_constructs.knowledge_base import (
    KnowledgeBase,
    KnowledgeBaseProps,
    ChunkingConfig,
    EmbeddingModel,
)

kb = KnowledgeBase(
    app,
    deployment_config=config,
    app_config="my-kb",
    kb_props=KnowledgeBaseProps(
        chunking=ChunkingConfig.semantic(max_tokens=400),
        embedding_model=EmbeddingModel.COHERE_ENGLISH_V3,
        inclusion_prefixes=["documents/"],
        retain_on_delete=False,  # dev only, deletes S3 bucket and contents on cdk destroy
    )
)
```

Note: retain_on_delete defaults to True i.e. the S3 bucket and any data therein will NOT be deleted. The stack should be emptied and deleted manually in this case. Otherwise, to avoid doing this, set retain_on_delete to False to allow
cdk to destroy the s3 bucket and any data located inside.

### Attaching to AgentCore

Use `KnowledgeBaseConfig` to wire a Knowledge Base into an AgentCore runtime:

```python
from gds_idea_cdk_constructs import DeploymentConfig
from gds_idea_cdk_constructs.agent_core import (
    AgentCore,
    AgentCoreProperties,
    KnowledgeBaseConfig,
)
from gds_idea_cdk_constructs.knowledge_base import KnowledgeBase

# Knowledge Base (all defaults: Titan V2, S3 Vectors, no chunking, auto-sync)
kb = KnowledgeBase(app, deployment_config=config, app_config="my-agent-kb")

# AgentCore Runtime (BuiltInAgent default + KB attached)
AgentCore(
    app,
    "MyAgentStack",
    props=AgentCoreProperties(
        runtime_name="my_kb_agent",
        knowledge_base=KnowledgeBaseConfig(knowledge_base=kb),
    )
)
```

For a CustomAgent with tuned retrieval settings:

```python
from gds_idea_cdk_constructs.agent_core import CustomAgent
from gds_idea_cdk_constructs.knowledge_base import ChunkingConfig, KnowledgeBaseProps

kb = KnowledgeBase(
    app,
    deployment_config=config,
    app_config="my-agent-kb",
    kb_props=KnowledgeBaseProps(
        chunking=ChunkingConfig.semantic(max_tokens=400),
        retain_on_delete=False,
    ),
)

AgentCore(
    app,
    "MyAgentStack",
    props=AgentCoreProperties(
        runtime_name="my_kb_agent",
        agent=CustomAgent(
            agent_code_directory="path/to/my_agent/",
        ),
        knowledge_base=KnowledgeBaseConfig(
            knowledge_base=kb,
            min_score=0.7,
        ),
    )
)
```

See [`examples/agent_with_kbase.py`](examples/agent_with_kbase.py) for a full working example.

### Manual integration (without AgentCore)

Use this pattern to query a Knowledge Base directly from a WebApp or Lambda — without an AgentCore runtime in between, and grant_retrieve the webapp or lambda role to give it access alongside any other LLM-based permissions:

```python
import aws_cdk as cdk

from gds_idea_cdk_constructs import AppConfig, DeploymentConfig
from gds_idea_cdk_constructs.knowledge_base import KnowledgeBase
from gds_idea_cdk_constructs.web_app import WebApp, WebAppContainerProperties

app = cdk.App()
cdk_env = cdk.Environment()
config = DeploymentConfig(cdk_env)
app_config = AppConfig(app_name="my-app", framework="streamlit")

# Knowledge Base
kb = KnowledgeBase(app, deployment_config=config, app_config="my-app")

# WebApp with KB env vars injected
webapp = WebApp(
    app,
    deployment_config=config,
    app_config=app_config,
    container_props=WebAppContainerProperties(
        environment_variables=kb.environment_variables,
    ),
)

# Grant the task role permission to query the KB directly
kb.grant_retrieve(webapp.task_role)

app.synth()
```

Your application code can then call the Bedrock Retrieve API:

```python
import os
import boto3

client = boto3.client("bedrock-agent-runtime", region_name="eu-west-2")

response = client.retrieve(
    knowledgeBaseId=os.environ["KB_ID"],
    retrievalQuery={"text": "What is the team standup schedule?"},
)

for result in response["retrievalResults"]:
    print(result["content"]["text"])
```

### WebApp with Agent example

[`examples/webapp_with_agent/`](examples/webapp_with_agent/) shows a full deployment connecting a Streamlit web app to a deployed AgentCore runtime, including local smoke testing with `idea-app`. See [`examples/webapp_with_agent/README.md`](examples/webapp_with_agent/README.md) for deployment and testing instructions.

### Configuration reference

#### `KnowledgeBaseProps`

| Property | Type | Default | Description |
|---|---|---|---|
| `storage_type` | `StorageType` | `S3_VECTORS` | Vector storage backend |
| `embedding_model` | `EmbeddingModel` | `TITAN_V2` | Bedrock embedding model |
| `embedding_dimensions` | `int \| None` | `None` (auto) | Vector dimensions (auto-detected from model) |
| `distance_metric` | `str` | `"cosine"` | Distance metric for vector index |
| `chunking` | `ChunkingConfig` | `ChunkingConfig.none()` | Document chunking strategy |
| `inclusion_prefixes` | `list[str]` | `[]` | S3 key prefixes to include (empty = all) |
| `data_deletion_policy` | `str` | `"DELETE"` | Vector cleanup when source is removed |
| `enable_auto_sync` | `bool` | `True` | SQS-debounced auto-sync on S3 upload |
| `sync_batch_window_seconds` | `int` | `300` | SQS batching window (max 300s) |
| `retain_on_delete` | `bool` | `True` | RETAIN removal policy for bucket + vectors |
| `description` | `str` | `""` | Description on the Bedrock KB resource |

#### `KnowledgeBaseConfig` (for AgentCore attachment)

| Property | Type | Default | Description |
|---|---|---|---|
| `knowledge_base` | `KnowledgeBase` | *(required)* | The KnowledgeBase stack to attach |
| `min_score` | `float` | `0.4` | Minimum relevance score threshold (0.0–1.0) |
| `enable_metadata` | `bool` | `False` | Include source metadata in retrieval results |

#### Chunking strategies

| Factory method | Key params | Description |
|---|---|---|
| `ChunkingConfig.none()` | — | No chunking; each file is one document |
| `ChunkingConfig.fixed_size(max_tokens, overlap_percentage)` | `300`, `20` | Fixed-size token chunks with overlap |
| `ChunkingConfig.hierarchical(max_tokens, overlap_percentage)` | `300`, `20` | Two-level parent/child chunks |
| `ChunkingConfig.semantic(max_tokens, buffer_size, breakpoint_percentile_threshold)` | `300`, `0`, `95` | Split on semantic boundaries |

## Permissions

Reusable IAM grant helpers for common AWS resource access patterns: Athena/Glue/S3/KMS, Secrets Manager, Bedrock, DynamoDB, and rAPId's shared Athena-backed database. Each `grant_*` function accepts an `iam.IGrantable` (a `Role`, `Function`, `Instance`, `Service`, etc.) and attaches a scoped IAM policy statement directly — no CDK resource construct needed for buckets/tables/secrets you don't own.

### Quick start

```python
from gds_idea_cdk_constructs.permissions import (
    grant_secret_read,
    grant_bedrock_invoke_model,
    grant_dynamodb_read_write_data,
    grant_s3_read,
)

# Read a secret whose name starts with "my-app/"
grant_secret_read(webapp.task_role, stack, "my-app/access")

# Invoke any Bedrock foundation model or inference profile
grant_bedrock_invoke_model(webapp.task_role, stack)

# Read/write a DynamoDB table (including its Global/Local Secondary Indexes)
grant_dynamodb_read_write_data(webapp.task_role, stack, "my-table")

# Read an S3 bucket you don't own
grant_s3_read(webapp.task_role, "my-data-bucket")
```

S3 and DynamoDB helpers come in `read`, `write` and `read_write` variants, each adding a single policy statement.

### Athena, Glue, S3, and KMS

```python
from gds_idea_cdk_constructs.permissions import AthenaSettings, grant_athena
athena_settings = AthenaSettings(cdk_env)
grant_athena(webapp.task_role, athena_settings, "my_database", "my-data-bucket")
```

`AthenaSettings` fetches the current account's Athena query results bucket name and KMS key ARN from the `/gds-idea-athena` SSM parameter (mirrors `DeploymentConfig`'s fetch pattern, kept separate since it's permissions-specific). Use `AthenaSettings.from_dict(cdk_env, config)` in tests or local development to avoid a real Parameter Store call.

If you need finer-grained control (e.g. only Glue access, or a different combination), the individual grant helpers `grant_athena_workgroup`, `grant_glue_catalog`, `grant_s3_read` / `grant_s3_write` / `grant_s3_read_write`, `grant_kms_encrypt_decrypt`, and `grant_athena_results` (the S3 + KMS composite for the results bucket alone) are all available too. `grant_athena_workgroup` and `grant_glue_catalog` take an `athena_settings` (instead of `stack`), which provides the account/region used to build their ARNs.

### rAPId database access

```python
from gds_idea_cdk_constructs.permissions import grant_rapid_database

grant_rapid_database(webapp.task_role, deployment_config, "my-app/rapid")
```

In production, grants direct access to rAPId's Athena workgroup, Glue catalog, data bucket, and query results bucket/KMS key (rAPId lives in the production account). In every other environment, grants `sts:AssumeRole` on rAPId's cross-account role instead, since access must be brokered through the production account. A secret holding rAPId API credentials is always granted, regardless of environment.

`AthenaSettings` is only needed in production, where it is fetched from Parameter Store for `deployment_config.cdk_env` unless you pass your own with `athena_settings=`. Other environments never read it.

### Configuration reference

#### Grant helpers

| Function | Grants | Key parameters |
|---|---|---|
| `grant_athena` | Composite: workgroup + Glue catalog + S3 data bucket + Athena results access for a table | `athena_settings`, `database_name`, `bucket_name`, `write=True`, `table_name_pattern="*"`, `workgroup_name="primary"`, `sid_prefix` |
| `grant_athena_workgroup` | Run/manage Athena queries in a workgroup | `workgroup_name="primary"`, `region` |
| `grant_glue_catalog` | Read a Glue database and its tables | `database_name`, `table_name_pattern="*"`, `region` |
| `grant_s3_read` | Read an S3 bucket | `bucket_name` |
| `grant_s3_write` | Write to an S3 bucket | `bucket_name` |
| `grant_s3_read_write` | Read and write an S3 bucket | `bucket_name` |
| `grant_kms_encrypt_decrypt` | Decrypt/encrypt with a KMS key | `key_arn` |
| `grant_athena_results` | Composite: S3 read/write + KMS access to the account's Athena results | `athena_settings`, `sid_prefix` |
| `grant_secret_read` | Read secrets matching a name prefix | `secret_name_prefix` |
| `grant_bedrock_invoke_model` | Invoke Bedrock foundation models and inference profiles | `model_ids=None` (all foundation models), `inference_profile_ids=None` (all inference profiles) |
| `grant_dynamodb_read_data` | Read a DynamoDB table and its indexes | `table_name`, `include_indexes=True`, `region` |
| `grant_dynamodb_write_data` | Write to a DynamoDB table and its indexes | `table_name`, `include_indexes=True`, `region` |
| `grant_dynamodb_read_write_data` | Read and write a DynamoDB table and its indexes | `table_name`, `include_indexes=True`, `region` |
| `grant_rapid_database` | Composite: query rAPId's shared database (direct in prod, assumed-role elsewhere) | `deployment_config`, `secret_name`, `athena_settings=None` |

Every function's first argument is an `iam.IGrantable` (`Role`, `Function`, `Instance`, `Service`, etc.), and every function accepts an optional `sid` keyword to name the statement. `sid` is omitted by default — a `Sid` only needs to be unique within a policy document if one is explicitly set, so all of these are safe to call multiple times on the same principal.

#### `AthenaSettings`

| Property | Type | Description |
|---|---|---|
| `account` | `str` | AWS account ID the settings apply to |
| `region` | `str` | AWS region the settings apply to |
| `results_bucket_name` | `str` | Account's Athena query results S3 bucket |
| `kms_key_arn` | `str` | KMS key ARN used to encrypt/decrypt query results |

Fetched from the `/gds-idea-athena` SSM parameter, a flat JSON object holding that account's `results_bucket_name` and `kms_key_arn`.
