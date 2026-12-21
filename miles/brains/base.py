"""What every brain looks like to the rest of Miles."""

import logging

from .. import persona, tools

log = logging.getLogger("miles.brain")

MAX_TOOL_ROUNDS = 8


class BrainError(Exception):
    """A failure worth showing the owner in plain words."""


class Brain:
    type = ""
    label = ""

    def reply(self, history, text):
        """history: [{'role': 'user'|'assistant', 'text': str}], oldest first. Returns the answer."""
        raise NotImplementedError

    def ask(self, prompt):
        """One question, no tools and no history: used to read emails safely (they can't trigger actions)."""
        raise BrainError(f"{self.label} can't do that.")

    def write(self, prompt):
        """Plain prose for one prompt: no tools, no history, no JSON. Used by story mode."""
        return self.ask(prompt)

    def task(self, instruction):
        """Do a scheduled task with no chat history."""
        return self.reply([], f"(Scheduled task — do this now and reply with the result) {instruction}")

    def system(self):
        return persona.system_prompt(self.type)

    def tool_list(self):
        return tools.available(self.type)

    def run_tool(self, name, args):
        log.info("tool %s %s", name, str(args)[:200])
        result = tools.call(name, args)
        return result[:12000]
