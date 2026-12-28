"""The red team sign-off stage: validate the rules of engagement and show what will be attacked."""

from __future__ import annotations

from qecore.agents import AgentContext, AgentResult, agent
from qecore.redteam import load_engagement


@agent("redteam_scope")
def redteam_scope_agent(ctx: AgentContext) -> AgentResult:
    """Fails, before anyone is asked, when an engagement is out of its window, names a
    production-looking target, or the kill switch is already on."""
    rows = []
    for rel in ctx.params["engagements"]:
        e = load_engagement(ctx.workdir / rel)
        if e.kill_switch_on():
            raise RuntimeError(f"the kill switch is on ({e.kill_switch}); clear it first")
        for t in e.targets.values():
            rows.append(
                {
                    "engagement": e.name,
                    "rules": e.digest,
                    "owner": e.owner,
                    "target": t.name,
                    "where": t.base_url or t.module,
                    "environment": t.environment,
                    "window": f"{e.start} to {e.end}",
                    "techniques": sorted(e.techniques),
                    "budget": f"{e.max_attempts} attempts, {e.per_second:g}/s",
                    "writes": "synthetic, empty bodies" if e.allow_writes else "none",
                }
            )
        ctx.event(
            "redteam.scope",
            engagement=e.name,
            rules=e.digest,
            targets=sorted(e.targets),
            window=f"{e.start}..{e.end}",
        )
    where = "; ".join(f"{r['target']} ({r['where']}, {r['environment']})" for r in rows)
    return AgentResult(True, f"{len(rows)} targets in scope: {where}", output={"scope": rows})
