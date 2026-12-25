"""Claude Code cancels a hook at its timeout (default 600 s for command hooks) and
drops what it had not flushed. The hook's own budget must end a run first, with
room left for one more 64 MB piece and the 5 s flush."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HOOKS_JSON = Path(__file__).resolve().parents[2] / "hooks" / "hooks.json"


def test_every_hook_has_a_timeout_above_the_run_budget(hook_module: Any) -> None:
    config = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    for event in ("Stop", "SessionEnd"):
        for group in config["hooks"][event]:
            for hook in group["hooks"]:
                assert hook.get("timeout", 0) >= hook_module.RUN_BUDGET_S * 2, f"{event} hook timeout"
