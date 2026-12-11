# IAM policies for the AgentCore adapter

Three roles, each with a trust policy and a permission policy. Replace `${ACCOUNT_ID}`, `${REGION}` and `${DEPLOYER_PRINCIPAL_ROLE_PATTERN}` before creating them. Every permission was tested by removing it and running the operation that uses it; the ones left are the ones that failed without it.

| Role | Used by | Files |
| --- | --- | --- |
| `tactus-agentcore-deployer` | The person or pipeline that creates and deletes runtimes, memories and the code bucket. Can only touch resources named `tactus_agentcore_*`, and can only create runtimes tagged `purpose=tactus-agentcore`. | `deployer-trust.json`, `deployer-permissions.json` |
| `tactus-agentcore-runtime-execution` | The runtime itself. Writes and reads events in memories named `tactus_agentcore_*`, writes its logs, invokes other `tactus_agentcore_*` runtimes (for children), and creates resume schedules. It needs no S3 access: AgentCore fetches the code. | `runtime-execution-trust.json`, `runtime-execution-permissions.json` |
| `tactus-agentcore-scheduler` | EventBridge Scheduler, to invoke a runtime session when a timer or a request timeout is due. | `scheduler-trust.json`, `scheduler-permissions.json` |

Things worth knowing:

- AgentCore does not check `iam:PassRole` when a runtime is created, so the condition on the deployer's pass-role permission is a precaution, not a control.
- `bedrock-agentcore:CreateAgentRuntime` is checked against `runtime/*` because the runtime id does not exist yet. The tag condition is what limits it.
- A newly changed IAM policy can make `sts:AssumeRole` fail for a few seconds. Retry.
- The deployer can delete log groups only under `/aws/bedrock-agentcore/runtimes/`, which `destroy` does for the runtime it deletes. `logs:DescribeLogGroups` cannot be scoped to a resource, so it is allowed on `*`.
- Tick schedules (`deploy --tick-every-minutes`) are created, updated (`tick-schedule --pause` and `--resume`) and deleted by the deployer, only under names that start with `tactus-tick-`. Creating one also needs `iam:PassRole` on the scheduler role. The resume schedules (`tactus-resume-*`) are a separate set that the runtime creates and `destroy` cleans up.
