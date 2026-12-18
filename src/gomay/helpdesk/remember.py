"""Plugins that carry knowledge into a turn: customer memory, open support cases and skills."""

from gomay.harness.plugin import Plugin, RunState, Stop
from gomay.harness.skills import SkillLibrary
from gomay.knowledge.concepts import SYMPTOMS, find_concepts
from gomay.knowledge.memory import MemoryStore, describe
from gomay.knowledge.support import note
from gomay.knowledge.text import find_skus

from .host import Host


class MemoryPlugin(Plugin):
    """Store what the customer allows, then recall what fits the question (F3, module 03)."""

    def __init__(self, store: MemoryStore, model_call=None) -> None:
        self.store = store
        self.model_call = model_call

    def on_message(self, run: RunState, text: str) -> Stop | None:
        host: Host = run.host
        number = 1 + len(run.session.of_type("user.message"))
        change = self.store.observe(host.session, text, number, self.model_call)
        if change.stored or change.forgotten:
            for fact in change.stored:
                host.trace(
                    "memory_write",
                    customer_id=fact.customer_id,
                    key=fact.key,
                    source=fact.source,
                    date=fact.date.isoformat(),
                )
            run.context["memory_changed"] = [
                *(f"Đã nhớ: {describe(f)}" for f in change.stored if f.active),
                *(f"Đã quên: {key}" for key in change.forgotten),
            ]
        facts = self.store.recall(host.session, text)
        # Audit access to preferences even when no store tool was needed (E03).
        # Never include the preferences or the raw question in the audit trail.
        host.trace(
            "memory_access",
            channel="audit",
            actor=host.session.customer_id,
            stored=len(change.stored),
            forgotten=len(change.forgotten),
            recalled=len(facts),
        )
        host.memory_dates.update(f.date for f in facts)
        if facts or run.session.turn == 1:
            host.trace("memory_read", customer_id=host.session.customer_id, count=len(facts))
        if facts:
            run.context["customer_preferences"] = [describe(f) for f in facts]
        run.session.append(
            "plugin.memory",
            stored=[f.model_dump(mode="json") for f in change.stored],
            forgotten=change.forgotten,
            refused=[r.code for r in change.refused],
            recalled=[f.model_dump(mode="json") for f in facts],
        )
        return None


class SupportCase(Plugin):
    """Keep the state of a repair case in the log, so it survives restarts and long pauses."""

    def on_run_start(self, run: RunState) -> None:
        saved = run.session.of_type("plugin.support")
        run.host.tried = list(saved[-1].data["tried"]) if saved else []

    def on_message(self, run: RunState, text: str) -> Stop | None:
        host: Host = run.host
        host.support = None
        host.support_message = text
        host.noted = bool(host.tried and "fixed" not in host.tried or find_concepts(text, SYMPTOMS))
        if host.noted:
            host.tried = note(text, host.tried)
            skus = find_skus(text)
            if len(skus) == 1 and not any(t.startswith("model:") for t in host.tried):
                host.tried.append(f"model:{skus[0]}")
        if host.tried:
            run.context["support_case_open"] = "fixed" not in host.tried
        return None

    def on_finish(self, run: RunState, stop, answer: str) -> None:
        host: Host = run.host
        if host.noted or host.support:
            kind = (
                host.support.kind
                if host.support
                else "resolved"
                if "fixed" in host.tried
                else "noted"
            )
            run.session.append("plugin.support", tried=host.tried, kind=kind)


class SkillActivation(Plugin):
    """Load a skill by intent (F5). The model need not spend a step on it, and general questions about
    policy never pull in the workflow that writes."""

    SKILL_OF = {"return_request": "returns", "support": "support"}

    def __init__(self, library: SkillLibrary) -> None:
        self.library = library

    def on_message(self, run: RunState, text: str) -> Stop | None:
        host: Host = run.host
        name = self.SKILL_OF.get(host.triage.intent) if host.triage else None
        loaded = {e.data["name"] for e in run.session.of_type("plugin.skill")}
        if name not in self.library.skills or name in loaded:
            return None
        skill = self.library.skills[name]
        run.session.append("plugin.skill", name=name)
        run.session.append(
            "harness.message",
            content=f"Đã nạp kỹ năng {name}, không cần gọi load_skill. Quy trình:\n{skill.body}",
        )
        host.trace("skill_loaded", name=name)
        return None
