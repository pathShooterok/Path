from dataclasses import dataclass, asdict, field, fields
from datetime import datetime, timezone
import json

from core.text import strip_controls


@dataclass
class Finding:
    kind: str
    value: str
    source: str
    evidence: str
    confidence: str = "low"
    source_type: str = "unknown"
    provider: str = ""
    classification: str = ""

    def __post_init__(self):
        for item in fields(self):
            setattr(self, item.name, strip_controls(getattr(self, item.name)))

    def to_dict(self):
        return asdict(self)


@dataclass
class Report:
    target: str
    started_at: str
    findings: list[Finding]
    seen_keys: set = field(default_factory=set, repr=False, compare=False)
    seen_count: int = field(default=0, repr=False, compare=False)

    def to_json(self):
        from core import __version__
        return json.dumps(
            {
                "tool": "path",
                "version": __version__,
                "target": self.target,
                "started_at": self.started_at,
                "findings": [
                    finding.to_dict()
                    for finding in self.findings
                ],
            },
            ensure_ascii=False,
            indent=2,
        )


def new_report(target: str) -> Report:
    return Report(
        target=target,
        started_at=datetime.now(timezone.utc).isoformat(),
        findings=[],
    )