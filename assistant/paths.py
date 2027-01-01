from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def orders_log(self) -> Path:
        return self.logs / "orders.jsonl"

    @property
    def notify_log(self) -> Path:
        return self.logs / "notify_outbox.jsonl"

    @property
    def assistant_log(self) -> Path:
        return self.logs / "assistant.log"

    @property
    def state_path(self) -> Path:
        return self.logs / "assistant_state.json"

    @property
    def alerts_path(self) -> Path:
        return self.root / "assistant" / "alerts.yaml"

    @property
    def swing_config(self) -> Path:
        return self.root / "swing_bot" / "config.yaml"


def repo_paths() -> Paths:
    return Paths(REPO_ROOT)
