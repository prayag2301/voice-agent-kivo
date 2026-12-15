from dataclasses import dataclass, field


@dataclass
class FieldValue:
    value: str
    on_screen: bool = False


@dataclass
class TaskState:
    step: str = "idle"
    fields: dict[str, FieldValue] = field(default_factory=dict)
    review: dict[str, str] | None = None
    duplicate: str | None = None  # EspoCRM's duplicate warning awaiting a fresh yes
    enum_issues: dict[str, str] = field(default_factory=dict)
    record_url: str | None = None
    last_spoken: str = ""
