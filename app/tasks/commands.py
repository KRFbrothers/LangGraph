"""Chat ke task/note commands. Inme Gemini call NAHI hota (free quota bachta hai).

    /task Ravi ko invoice bhejna   -> naya task (number milta hai, jaise #3)
    /tasks                         -> khule tasks ki list
    /done 3                        -> task #3 poora
    /note Wifi ka naya plan 999 ka -> note save
    /notes                         -> pichhle 10 notes

Graph sabse pehle yahi check karta hai (dekho app/graph/main_graph.py). Command
mile to seedha jawab, chat model tak baat jaati hi nahi.
"""

from __future__ import annotations

import logging

from app.tasks.store import TaskItem, TaskStore

log = logging.getLogger(__name__)

COMMANDS = ("/task", "/tasks", "/done", "/note", "/notes")
MAX_TEXT_CHARS = 500
LIST_LIMIT = 20
NOTES_LIMIT = 10

HELP = (
    "Commands: /task <kaam> (naya task), /tasks (list), /done <number> (task poora), "
    "/note <baat> (note save), /notes (pichhle notes)."
)


def command_of(text: str) -> str | None:
    """Message ka pehla shabd task command hai? To wahi (chhote akshar mein)."""
    first = (text or "").strip().split(None, 1)
    if not first:
        return None
    word = first[0].lower()
    return word if word in COMMANDS else None


def task_line(t: TaskItem) -> str:
    return f"#{t.id} {t.text}"


class TaskCommands:
    """store=None = tasks band (jaise DB table nahi bani). Tab bas wajah batate hain."""

    def __init__(self, store: TaskStore | None, off_reason: str | None = None):
        self.store = store
        self.off_reason = off_reason or "Tasks abhi band hain."

    async def handle(self, text: str) -> str:
        cmd = command_of(text)
        if cmd is None:
            return HELP
        if self.store is None:
            return self.off_reason
        parts = text.strip().split(None, 1)
        arg = " ".join(parts[1].split()) if len(parts) > 1 else ""
        try:
            if cmd == "/task":
                return await self._add_task(arg)
            if cmd == "/tasks":
                return await self._list_tasks()
            if cmd == "/done":
                return await self._done(arg)
            if cmd == "/note":
                return await self._add_note(arg)
            return await self._list_notes()
        except Exception:  # noqa: BLE001 - DB fail par saaf jawab, graph mat todo
            log.exception("Task command %s fail", cmd)
            return "Abhi save/padh nahi paaya (database error). Thodi der baad try karo."

    async def _add_task(self, arg: str) -> str:
        if not arg:
            return "Task ka kaam bhi likho, jaise: /task Ravi ko invoice bhejna"
        if len(arg) > MAX_TEXT_CHARS:
            return f"Task bahut lamba hai ({len(arg)} akshar). {MAX_TEXT_CHARS} se chhota likho."
        t = await self.store.add_task(arg)
        return f"Task save: {task_line(t)}. Poora hone par likho: /done {t.id}"

    async def _list_tasks(self) -> str:
        items = await self.store.open_tasks(LIST_LIMIT + 1)
        if not items:
            return "Koi khula task nahi. Naya: /task <kaam>"
        lines = [f"Khule tasks ({min(len(items), LIST_LIMIT)}{'+' if len(items) > LIST_LIMIT else ''}):"]
        lines += [f"- {task_line(t)}" for t in items[:LIST_LIMIT]]
        lines.append("Poora hone par: /done <number>")
        return "\n".join(lines)

    async def _done(self, arg: str) -> str:
        num = arg.lstrip("#")
        if not num.isdigit():
            return "Task ka number likho, jaise: /done 3 (list: /tasks)"
        task_id = int(num)
        t = await self.store.mark_done(task_id)
        if t is not None:
            return f"Badhiya, task poora: {task_line(t)}"
        old = await self.store.get_task(task_id)
        if old is not None and old.done:
            return f"Task #{task_id} pehle se poora hai."
        return f"Task #{task_id} nahi mila. List dekho: /tasks"

    async def _add_note(self, arg: str) -> str:
        if not arg:
            return "Note ka text bhi likho, jaise: /note Wifi ka naya plan 999 ka hai"
        if len(arg) > MAX_TEXT_CHARS:
            return f"Note bahut lamba hai ({len(arg)} akshar). {MAX_TEXT_CHARS} se chhota likho."
        n = await self.store.add_note(arg)
        return f"Note save (#{n.id})."

    async def _list_notes(self) -> str:
        items = await self.store.recent_notes(NOTES_LIMIT)
        if not items:
            return "Abhi koi note nahi. Naya: /note <baat>"
        lines = [f"Pichhle {len(items)} notes (naya pehle):"]
        lines += [f"- #{n.id} {n.text}" for n in items]
        return "\n".join(lines)
