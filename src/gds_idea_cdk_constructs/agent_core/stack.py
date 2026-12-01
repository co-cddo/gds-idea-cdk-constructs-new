import json
import shutil
import tempfile
from pathlib import Path

import aws_cdk.aws_bedrock_agentcore_alpha as agentcore
from aws_cdk import (
    CfnOutput,
    Duration,
    Stack,
    aws_bedrockagentcore as bedrockagentcore,
    aws_iam as iam,
    aws_ssm as ssm,
)
from constructs import Construct

from .props import (
    _DEFAULT_AGENT_CODE_DIR,
    AgentCoreProperties,
    BuiltInAgent,
)

# Name of the prompt file the agent template reads at startup.
_BUNDLED_PROMPT_FILE = "system_prompt.md"


def _stage_agent_code(system_prompt: str, destination: Path) -> str:
    """Copy the built-in agent template and add the system prompt as a file.

    The prompt travels in the container image, so it has no length limit. (An
    environment variable is limited to 2048 characters.)

    Args:
        system_prompt: The prompt text, written to ``system_prompt.md``.
        destination: Directory to copy the template into.

    Returns:
        The directory to build the image from.
    """
    shutil.copytree(
        _DEFAULT_AGENT_CODE_DIR,
        destination,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        dirs_exist_ok=True,
    )
    (destination / _BUNDLED_PROMPT_FILE).write_text(system_prompt, encoding="utf-8")
    return str(destination)


def _gateway_ssm_path(gateway_name: str, attribute: str) -> str:
    """SSM parameter path published by the gateway repository."""
    return f"/gds-idea/gateways/{gateway_name}/{attribute}"


def _cedar_permit(principal: str, gateway_arn: str, targets: list[str]) -> str:
    """Build the Cedar policy that lets one role call the given targets.

    The gateway sees an assumed-role caller as ``assumed-role/<role>`` with the
    session name removed, so the principal is matched exactly. A policy that
    names actions must name the gateway it applies to. Action names take no
    wildcard, so each target is listed; a target covers all of its tools.

    Args:
        principal: Assumed-role ARN without a session name.
        gateway_arn: ARN of the gateway the policy applies to. May be a token.
        targets: Names of the gateway targets the role may call.

    Returns:
        The Cedar policy statement.
    """
    actions = ", ".join(f'AgentCore::Action::"{target}"' for target in targets)
    return (
        "permit(\n"
        f'  principal == AgentCore::IamEntity::"{principal}",\n'
        f"  action in [{actions}],\n"
        f'  resource == AgentCore::Gateway::"{gateway_arn}"\n'
        ");"
    )


def _check_env_var_values(env_vars: dict[str, str]) -> None:
    """Fail synth if AgentCore would reject an env var value.

    AgentCore rejects control characters (0x00-0x1F and 0x7F), such as newlines.

    Raises:
        ValueError: If a value contains a control character.
    """
    for name, value in env_vars.items():
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
            raise ValueError(
                f"Environment variable {name!r} contains a newline or other "
                "control character, which AgentCore rejects. Encode the value "
                "(for example with json.dumps) and decode it in your agent."
            )


class AgentCore(Stack):
    """CDK Stack that deploys an Amazon Bedrock AgentCore Runtime.

    Provisions the runtime with memory and permissions.

    Args:
        scope: The parent construct.
        construct_id: The construct ID.
        props: Configuration properties for the AgentCore runtime.
        **kwargs: Additional stack arguments (e.g. env, description).
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: AgentCoreProperties,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # --- Resolve agent mode ---
        if isinstance(props.agent, BuiltInAgent):
            code_dir = _DEFAULT_AGENT_CODE_DIR
            if props.agent.system_prompt:
                # CDK copies the files while the runtime is built below, so the
                # directory only needs to outlive this constructor. Keeping it
                # on the stack deletes it when the stack is garbage collected.
                self._staged_agent_code = tempfile.TemporaryDirectory(
                    prefix="agent-code-"
                )
                code_dir = _stage_agent_code(
                    props.agent.system_prompt, Path(self._staged_agent_code.name)
                )
            env_vars = {
                **props.agent.model.to_envs(),
                "REGION": self.region,
                "LOG_LEVEL": props.agent.log_level,
            }
            model_id = props.agent.model.model_id
        else:  # CustomAgent
            code_dir = props.agent.agent_code_directory
            env_vars = {
                "MODEL_ID": props.agent.model_id,
                "REGION": self.region,
                **props.agent.environment_variables,
            }
            model_id = props.agent.model_id

        # --- Memory (optional) ---
        memory = None
        if props.memory:
            memory = agentcore.Memory(
                self,
                "AgentMemory",
                memory_name=props.memory.name,
                description=props.memory.description,
            )
            memory.node.find_child("Memory").apply_removal_policy(props.removal_policy)
            env_vars["MEMORY_ID"] = memory.memory_id

        # --- Knowledge Base (optional)
        if props.knowledge_base:
            kb_config = props.knowledge_base
            env_vars.update(kb_config.knowledge_base.environment_variables)
            env_vars["MIN_SCORE"] = str(kb_config.min_score)
            env_vars["RETRIEVE_ENABLE_METADATA_DEFAULT"] = str(
                kb_config.enable_metadata
            ).lower()

        # --- Gateway (optional) ---
        gateway_arns: list[str] = []
        if props.gateway:
            gateway_urls = []
            for gateway_name in props.gateway.gateways:
                gateway_urls.append(
                    ssm.StringParameter.value_for_string_parameter(
                        self, _gateway_ssm_path(gateway_name, "url")
                    )
                )
                gateway_arns.append(
                    ssm.StringParameter.value_for_string_parameter(
                        self, _gateway_ssm_path(gateway_name, "arn")
                    )
                )
            # to_json_string (not json.dumps) so deploy-time SSM tokens resolve
            env_vars["GATEWAY_URLS"] = self.to_json_string(gateway_urls)
            env_vars["GATEWAY_TARGETS"] = json.dumps(props.gateway.targets)

        # --- Artifact + Runtime ---
        code_artifact = agentcore.AgentRuntimeArtifact.from_asset(
            directory=code_dir,
            platform=props.platform,
        )

        # A fixed role name lets the gateway policies below refer to this role.
        # A generated name changes if the role is replaced.
        # Same settings as the role the runtime would create for itself.
        role_name = f"{props.runtime_name}-{self.region}"
        execution_role = iam.Role(
            self,
            "AgentCoreRuntimeRole",
            role_name=role_name,
            assumed_by=iam.ServicePrincipal("bedrock-agentcore.amazonaws.com"),
            description="Execution role for Bedrock Agent Core Runtime",
            max_session_duration=Duration.hours(8),
        )

        _check_env_var_values(env_vars)
        runtime = agentcore.Runtime(
            self,
            "AgentCoreRuntime",
            runtime_name=props.runtime_name,
            agent_runtime_artifact=code_artifact,
            description=props.description,
            environment_variables=env_vars,
            execution_role=execution_role,
        )

        # --- Gateway policies ---
        # A gateway enforces its Cedar policies: a caller that no policy permits
        # sees no tools. The policy goes in the gateway's own policy engine,
        # whose ID the gateway publishes to SSM.
        if props.gateway:
            principal = f"arn:aws:sts::{self.account}:assumed-role/{role_name}"
            for gateway_name, gateway_arn in zip(
                props.gateway.gateways, gateway_arns, strict=True
            ):
                bedrockagentcore.CfnPolicy(
                    self,
                    f"GatewayPolicy-{gateway_name}",
                    name=props.runtime_name,
                    policy_engine_id=ssm.StringParameter.value_for_string_parameter(
                        self, _gateway_ssm_path(gateway_name, "policy-engine-id")
                    ),
                    definition=bedrockagentcore.CfnPolicy.PolicyDefinitionProperty(
                        cedar=bedrockagentcore.CfnPolicy.CedarPolicyProperty(
                            statement=_cedar_permit(
                                principal, gateway_arn, props.gateway.targets
                            )
                        )
                    ),
                    description=(
                        f"Lets the {props.runtime_name} agent call its targets "
                        f"on {gateway_name}."
                    ),
                )

        # Expose cross-stack attributes
        self.runtime_role = runtime.role
        self.runtime_arn = runtime.agent_runtime_arn

        # --- Permissions ---
        # Model access (only for BuiltInAgent)
        if model_id:
            # Cross-region inference profiles (us., eu., ap.) route to foundation
            # models in other regions. IAM needs access to both the profile and
            # the underlying foundation model (wildcard region).
            prefix = model_id.split(".")[0]
            if prefix in ("us", "eu", "ap"):
                base_model_id = model_id[len(prefix) + 1 :]
                model_resources = [
                    (
                        f"arn:aws:bedrock:{self.region}:{self.account}"
                        f":inference-profile/{model_id}"
                    ),
                    f"arn:aws:bedrock:*::foundation-model/{base_model_id}",
                ]
            else:
                model_resources = [
                    f"arn:aws:bedrock:{self.region}::foundation-model/{model_id}"
                ]
            runtime.role.add_to_policy(
                iam.PolicyStatement(
                    actions=[
                        "bedrock:InvokeModel",
                        "bedrock:InvokeModelWithResponseStream",
                    ],
                    resources=model_resources,
                )
            )

        # Memory access (only if memory was created)
        if memory:
            memory.grant_read(runtime)
            memory.grant_write(runtime)

        # Broad permission to look at what log groups exist
        runtime.role.add_to_policy(
            iam.PolicyStatement(
                actions=["logs:DescribeLogGroups"],
                resources=[f"arn:aws:logs:{self.region}:{self.account}:log-group:*"],
            )
        )

        # Strict permission to write logs
        runtime.role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "logs:CreateLogGroup",
                    "logs:CreateLogStream",
                    "logs:PutLogEvents",
                    "logs:DescribeLogStreams",
                ],
                resources=[
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:/aws/bedrock-agentcore/*",
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:aws/spans:*",
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:/aws/application-signals/data:*",
                ],
            )
        )

        # X-Ray Tracing
        runtime.role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "xray:PutTraceSegments",
                    "xray:PutTelemetryRecords",
                    "xray:GetSamplingRules",
                    "xray:GetSamplingTargets",
                ],
                resources=["*"],
            )
        )

        # Application Signals & Spans (OpenTelemetry)
        runtime.role.add_to_policy(
            iam.PolicyStatement(
                actions=["logs:PutLogEvents"],
                resources=[
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:aws/spans:*",
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:/aws/application-signals/data:*",
                ],
                conditions={
                    "ArnLike": {
                        "aws:SourceArn": (
                            f"arn:aws:logs:{self.region}:{self.account}:log-group:*"
                        )
                    },
                    "StringEquals": {"aws:SourceAccount": self.account},
                },
            )
        )

        # CloudWatch Metrics
        runtime.role.add_to_policy(
            iam.PolicyStatement(
                actions=["cloudwatch:PutMetricData"],
                resources=["*"],
                conditions={
                    "StringEquals": {"cloudwatch:namespace": "bedrock-agentcore"}
                },
            )
        )

        # AgentCore Identity Access
        runtime.role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "bedrock-agentcore:GetWorkloadAccessToken",
                    "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
                    "bedrock-agentcore:GetWorkloadAccessTokenForUserId",
                ],
                resources=[
                    f"arn:aws:bedrock-agentcore:{self.region}:{self.account}:workload-identity-directory/default",
                    f"arn:aws:bedrock-agentcore:{self.region}:{self.account}:workload-identity-directory/default/workload-identity/*",
                ],
            )
        )

        # Knowledge Base permissions
        if props.knowledge_base:
            props.knowledge_base.knowledge_base.grant_retrieve(runtime.role)

        # Gateway permissions: InvokeGateway is per gateway and needs the exact ARN
        if gateway_arns:
            runtime.role.add_to_policy(
                iam.PolicyStatement(
                    sid="GatewayInvoke",
                    actions=["bedrock-agentcore:InvokeGateway"],
                    resources=gateway_arns,
                )
            )

        # Show outputs
        CfnOutput(self, "RuntimeArn", value=runtime.agent_runtime_arn)
        CfnOutput(self, "RuntimeRoleArn", value=runtime.role.role_arn)

    # ------------------------------------------------------------------
    # Cross-Stack integration
    # ------------------------------------------------------------------

    def grant_invoke(self, grantee: iam.IGrantable) -> None:
        """Grant permissions to invoke this AgentCore runtime.

        Grants the grantee ``bedrock-agentcore:InvokeAgentRuntime`` on the
        runtime ARN and on its ``DEFAULT`` endpoint. AWS checks both, and the
        ``DEFAULT`` endpoint is what callers invoke.

        Args:
            grantee: The IAM principal to grant permissions to (e.g. a
                task role from a
                :class:`~gds_idea_cdk_constructs.web_app.WebApp` stack).

        Example:
            ::

                agent = AgentCore(app, "AgentStack", props=AgentCoreProperties(...))
                webapp = WebApp(app, ...)
                agent.grant_invoke(webapp.task_role)
        """
        grantee.grant_principal.add_to_principal_policy(
            iam.PolicyStatement(
                sid="AgentCoreInvoke",
                actions=["bedrock-agentcore:InvokeAgentRuntime"],
                resources=[
                    self.runtime_arn,
                    f"{self.runtime_arn}/runtime-endpoint/DEFAULT",
                ],
            )
        )

    @property
    def environment_variables(self) -> dict[str, str]:
        """Environment variables for containers invoking this runtime.

        Returns a dict suitable for passing into
        :class:`~gds_idea_cdk_constructs.web_app.WebAppContainerProperties`
        ``environment_variables``:

        - ``AGENTCORE_RUNTIME_ARN``: The AgentCore runtime ARN.

        Example:
            ::

                container_props = WebAppContainerProperties(
                    environment_variables={
                        **agent.environment_variables,
                        "MY_OTHER_VAR": "value",
                    },
                )
        """
        return {"AGENTCORE_RUNTIME_ARN": self.runtime_arn}
