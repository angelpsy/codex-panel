from dataclasses import dataclass


@dataclass(frozen=True)
class ExecutionProfile:
    model: str
    effort: str

    @property
    def settings(self):
        return self.model, self.effort
