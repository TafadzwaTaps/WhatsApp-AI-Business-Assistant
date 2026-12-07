"""PreToolUse guard for WaziBot marketing agents (attached only in .claude/agents/marketing-*.md).

Blocks a Write/Edit/NotebookEdit when:
  * marketing/STOP exists (emergency stop), or
  * the target is outside <project>/marketing/, or
  * the target is a protected policy/fact file the founder owns.
Exit 2 + stderr = block (Claude Code hook contract). Fails closed on bad input.
Uses only the standard library; reads nothing but the hook JSON on stdin.
"""
import json
import os
import sys

PROTECTED = {
    "AGENT_RULES.md",
    "APPROVAL_POLICY.md",
    "AUTOMATION_POLICY.md",
    "PRODUCT_FACTS.md",
    "STOP",
    ".gitignore",
}


def block(msg: str) -> None:
    sys.stderr.write("marketing-write-guard: " + msg + "\n")
    sys.exit(2)


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        block("could not read hook input; write refused.")
    tool_input = data.get("tool_input") or {}
    target = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not target:
        block("no file path in tool input; write refused.")

    project = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    marketing = os.path.normcase(os.path.realpath(os.path.join(project, "marketing")))

    if os.path.exists(os.path.join(marketing, "STOP")):
        block("marketing/STOP exists, so marketing work is paused. Delete the file to resume.")

    path = target if os.path.isabs(target) else os.path.join(project, target)
    real = os.path.normcase(os.path.realpath(path))
    if not (real == marketing or real.startswith(marketing + os.sep)):
        block(f"marketing agents may only write inside marketing/ (refused: {target}). "
              "Write an engineering request under marketing/ instead.")

    rel = os.path.relpath(real, marketing)
    if os.path.dirname(rel) == "" and rel.lower() in {p.lower() for p in PROTECTED}:
        block(f"{os.path.basename(target)} is founder-owned. Propose the change in "
              "marketing/reports/compliance/ instead.")
    sys.exit(0)


if __name__ == "__main__":
    main()
