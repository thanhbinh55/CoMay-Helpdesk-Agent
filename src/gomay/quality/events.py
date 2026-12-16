from gomay.contracts.quality import Event


class EventLog:
    """One in-memory sink per demo run."""

    def __init__(self):
        self.events: list[Event] = []

    def emit(self, event: Event) -> None:
        # TODO(D1): sanitize before persistence, split trace and audit JSONL.
        self.events.append(event.model_copy(update={"seq": len(self.events) + 1}))
