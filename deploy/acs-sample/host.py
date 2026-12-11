"""An Agent Control Specification host that takes its policy from ADRP.

Runs the real ACS flow: `ActivatedPolicy.activate` on a `remote_policy` YAML, an
`AsyncAcsInterceptor` registered with an agent-hooks emitter, and one
`pre_tool_call` per tool. ACS downloads the policy from `adrp serve`, evaluates the
Rego locally, and the emitter enforces the verdict.

    python host.py --endpoint http://127.0.0.1:8088 --tools a,b,c [--then "<command>"]
    ADRP_SERVE_API_KEY=… python host.py --endpoint https://<adrp host> --tools a,b,c

With --then, the command runs after the first pass (for example, ratifying a new
decision); the host then waits for its next polls and asks again.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shlex
import subprocess
import tempfile
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

from agent_control_spec import ActivatedPolicy, AsyncAcsInterceptor
from agent_control_spec_remote_policy import RemotePolicyFileLoader
from agent_control_spec_remote_policy.auth import CredentialProviderRegistry
from agent_hooks import AgentContextBuilder, Decision, InterceptionBlocked, InterceptionEmitter, Verdict
from agent_hooks.approval import ApprovalOutcome, ApprovalRequest, ApprovalResolution


class ApiKey:
    """Sends ADRP_SERVE_API_KEY as a bearer token, the way adrp serve expects it."""

    def __init__(self, key: str) -> None:
        self.key = key

    async def authorization(self) -> str:
        return f"Bearer {self.key}"


@asynccontextmanager
async def api_key_from_env(options: Mapping[str, object]) -> AsyncGenerator[ApiKey, None]:
    name = options.get("env", "ADRP_SERVE_API_KEY")
    key = os.environ.get(str(name))
    if not key:
        raise RuntimeError(f"${name} is not set")
    yield ApiKey(key)


class Owner:
    """Stands in for the person who answers an ADRP escalation (Teams, a ticket, a pager).

    ADRP puts the outcome, the action and the decisions in the approval block. This
    owner approves ALWAYS ASK actions; an UNRESOLVED action has no rule at all, so it
    stays unresolved until the authority that owns the topic writes one.
    """

    def resolve(self, request: ApprovalRequest, /) -> ApprovalResolution:
        block = request.verdict.approval or {}
        print(f"    -> approval asked: {block.get('outcome')} {block.get('action')!r} {block.get('decisions')}")
        if block.get("outcome") == "ALWAYS_ASK":
            return ApprovalResolution(ApprovalOutcome.APPROVE, request.context_identity,
                                      Verdict(decision=Decision.ALLOW, reason="approved_by_owner"))
        return ApprovalResolution(ApprovalOutcome.UNRESOLVED, request.context_identity)


async def ask(emitter: InterceptionEmitter, agent: str, tool: str) -> None:
    context = AgentContextBuilder(agent_id=agent, framework="adrp-acs-sample", session_id="sample").pre_tool_call(
        call_id=f"call-{tool}", name=tool, args={}
    )
    try:
        outcome = await emitter.emit(context)
        verdict, ran = outcome.record.verdict, True
    except InterceptionBlocked as blocked:
        verdict, ran = blocked.result.verdict, False
    print(f"  {tool:<28} {verdict.decision.value:<6} {'ran' if ran else 'blocked':<8} {verdict.reason or ''}")
    if verdict.message:
        print(f"  {'':<28} {verdict.message}")


def remote_policy_yaml(endpoint: str, agent: str, tenant: str, policy: str, poll: int) -> str:
    """The host's remote_policy configuration. ACS sends a credential only over HTTPS."""
    lines = ["remote_policy:", f"  endpoint: {endpoint}"]
    if endpoint.startswith("http://"):
        lines.append("  allow_insecure_localhost: true   # loopback only, and never with a credential")
    else:
        lines += ["  credential_ref: adrp", "  credentials:", "    adrp:", "      provider: api_key_env",
                  "      options:", "        env: ADRP_SERVE_API_KEY"]
    lines += [f"  poll_interval_seconds: {poll}", "  request_timeout_seconds: 4", "  agents:",
              f"    - agent_id: {agent}", f"      tenant_id: {tenant}", f"      policy_id: {policy}"]
    return "\n".join(lines) + "\n"


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--endpoint", required=True, help="adrp serve base URL")
    parser.add_argument("--tenant", default="contoso")
    parser.add_argument("--policy", default="release-bot")
    parser.add_argument("--poll", type=int, default=5, help="poll interval in seconds (ACS minimum 5)")
    parser.add_argument("--agent", default="release-bot")
    parser.add_argument("--tools", required=True, help="comma-separated tool names to call")
    parser.add_argument("--then", help="command to run after the first pass")
    parser.add_argument("--wait", type=float, default=12, help="seconds to wait for the next polls")
    args = parser.parse_args()

    config = remote_policy_yaml(args.endpoint.rstrip("/"), args.agent, args.tenant, args.policy, args.poll)
    print(config)
    path = Path(tempfile.mkdtemp()) / "policies.yaml"
    path.write_text(config)
    loader = RemotePolicyFileLoader(registry=CredentialProviderRegistry({"api_key_env": api_key_from_env}))
    policy = ActivatedPolicy.activate(str(path), remote_loader=loader)
    async with AsyncAcsInterceptor(policy) as control:
        emitter = InterceptionEmitter(timeout=15, resolver=Owner()).register(control, control.name)  # type: ignore[arg-type]
        print("Policy downloaded from adrp serve; asking before each tool call:")
        for tool in args.tools.split(","):
            await ask(emitter, args.agent, tool)
        if args.then:
            print(f"\n$ {args.then}")
            subprocess.run(shlex.split(args.then), check=True)
            print(f"Waiting {args.wait:g}s for the next poll…")
            await asyncio.sleep(args.wait)
            print("Asking again:")
            for tool in args.tools.split(","):
                await ask(emitter, args.agent, tool)


if __name__ == "__main__":
    asyncio.run(main())
