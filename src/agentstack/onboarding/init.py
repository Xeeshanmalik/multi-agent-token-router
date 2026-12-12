"""Pure project initialization planning and explicit guarded application."""

from pathlib import Path

from agentstack.contracts import InitChange, InitPlan, InitResult
from agentstack.onboarding.init_content import (
    config_verify,
    fresh_config,
    ignored,
    managed_agents,
    mcp_config,
)
from agentstack.onboarding.init_detect import candidates
from agentstack.onboarding.init_io import (
    PROJECT_FILES,
    apply_plan,
    canonical_root,
    change,
    inspect,
)


class ProjectInitializer:
    """Plan/apply project files without probing tools, executing commands or starting models."""

    def plan(self, root: Path, *, verify: str | None = None) -> InitPlan:
        """Prepare supported changes; only supplied verify text is proposed in fresh config."""
        root = canonical_root(root)
        entries = {name: inspect(root, name) for name in sorted(PROJECT_FILES)}
        warnings: list[str] = []
        changes: list[InitChange] = []
        commands: list[str] = []
        config = entries["agentstack.yaml"]
        existing_verify = None
        if config.kind != "missing":
            existing_verify = config_verify(config)
            changes.append(
                InitChange(
                    path="agentstack.yaml", operation="preserve", before_sha256=config.digest
                )
            )
            if verify is not None and verify != existing_verify:
                warnings.append("existing verify configuration was preserved")
        else:
            commands, detection_warnings = candidates(root)
            warnings += detection_warnings
            changes.append(change("agentstack.yaml", config, fresh_config(verify)))
        changes.append(
            change("AGENTS.md", entries["AGENTS.md"], managed_agents(entries["AGENTS.md"]))
        )
        for name in ("CLAUDE.md", "GEMINI.md"):
            previous = entries[name]
            if previous.kind == "missing":
                changes.append(InitChange(path=name, operation="symlink", target="AGENTS.md"))
            else:
                changes.append(
                    InitChange(path=name, operation="preserve", before_sha256=previous.digest)
                )
                if previous.kind != "symlink" or previous.target != "AGENTS.md":
                    warnings.append(f"existing {name} content/link was preserved")
        mcp = entries[".mcp.json"]
        rendered = mcp_config(mcp)
        changes.append(
            InitChange(path=".mcp.json", operation="preserve", before_sha256=mcp.digest)
            if rendered is None
            else change(".mcp.json", mcp, rendered)
        )
        changes.append(change(".gitignore", entries[".gitignore"], ignored(entries[".gitignore"])))
        return InitPlan(
            root=root,
            changes=changes,
            verify_candidates=commands,
            suggested_verify=existing_verify or (commands[0] if commands else None),
            initialized=config.kind == "file",
            warnings=warnings,
        )

    def apply(self, plan: InitPlan) -> InitResult:
        """Apply a fully revalidated plan, preserving other files and concurrent changes."""
        return apply_plan(plan, allowed=PROJECT_FILES)
