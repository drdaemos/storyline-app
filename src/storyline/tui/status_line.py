"""One-line status and key hints shown below the prompt."""

from rich.text import Text
from textual.reactive import reactive
from textual.widget import Widget

NEW_MESSAGES_STATUS = "new messages below · scroll down to follow"


class StatusLine(Widget):
    """Shows the current activity or key hints, plus an unseen-messages notice."""

    DEFAULT_CSS = """
    StatusLine { dock: bottom; height: 2; padding: 1 3 0 3; color: $text-muted; text-style: dim; }
    """

    text: reactive[str] = reactive("")
    has_unseen_messages: reactive[bool] = reactive(False)

    def render(self) -> Text:
        if self.has_unseen_messages:
            return Text(f"{self.text} · {NEW_MESSAGES_STATUS}")
        return Text(self.text)
