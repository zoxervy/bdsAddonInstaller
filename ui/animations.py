"""
Animated spinners and loading indicators for terminal UI.
"""
import sys
import time
import threading
from typing import Optional

from .terminal import _COLOR_ENABLED, c_cyan, c_green, c_yellow, c_red, strip_ansi, display_len, terminal_width


class Spinner:
    """Animated spinner for long-running operations."""

    STYLES = {
        "dots": ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"],
        "line": ["-", "\\", "|", "/"],
        "arrow": ["←", "↖", "↑", "↗", "→", "↘", "↓", "↙"],
        "bounce": ["⠁", "⠂", "⠄", "⠂"],
        "pulse": ["◐", "◓", "◑", "◒"],
        "grow": ["▁", "▂", "▃", "▄", "▅", "▆", "▇", "█", "▇", "▆", "▅", "▄", "▃", "▂"],
    }

    def __init__(self, message: str = "Working", style: str = "dots", color_func=None):
        """
        Args:
            message: Status message to display
            style: Animation style from STYLES dict
            color_func: Optional color function (e.g., c_cyan)
        """
        self.message = message
        self.frames = self.STYLES.get(style, self.STYLES["dots"])
        self.color_func = color_func or (c_cyan if _COLOR_ENABLED else lambda x: x)
        self._stop = False
        self._thread: Optional[threading.Thread] = None
        self._frame_idx = 0

    def _animate(self):
        """Animation loop running in background thread."""
        width = terminal_width()
        while not self._stop:
            frame = self.frames[self._frame_idx % len(self.frames)]
            colored_frame = self.color_func(frame)
            line = f"  {colored_frame} {self.message}"
            padding = " " * max(0, width - display_len(line))
            sys.stdout.write(f"\r{line}{padding}")
            sys.stdout.flush()
            self._frame_idx += 1
            time.sleep(0.08)

    def start(self):
        """Start the spinner animation."""
        if not sys.stdout.isatty():
            print(f"  {self.message}")
            return self
        self._stop = False
        self._thread = threading.Thread(target=self._animate, daemon=True)
        self._thread.start()
        return self

    def stop(self, final_message: Optional[str] = None, symbol: str = "✓", color_func=None):
        """Stop the spinner and display final status.

        Args:
            final_message: Optional completion message (uses original if None)
            symbol: Status symbol (✓, ✗, ⚠)
            color_func: Color function for final message
        """
        if not sys.stdout.isatty():
            if final_message:
                print(f"  {final_message}")
            return

        self._stop = True
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.5)

        width = terminal_width()
        message = final_message or self.message
        color = color_func or c_green
        line = f"  {color(symbol)} {message}"
        padding = " " * max(0, width - display_len(line))
        sys.stdout.write(f"\r{line}{padding}\n")
        sys.stdout.flush()

    def update(self, message: str):
        """Update the spinner message while running."""
        self.message = message

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self.stop()
        else:
            self.stop(f"Failed: {self.message}", "✗", c_red)


def spinner(message: str = "Working", style: str = "dots") -> Spinner:
    """Create and return a new Spinner instance."""
    return Spinner(message, style)


class ProgressSpinner:
    """Spinner that shows both animation and completion percentage."""

    def __init__(self, total: int, message: str = "Processing", style: str = "dots"):
        self.total = total
        self.current = 0
        self.message = message
        self.spinner = Spinner(self._format_message(), style)

    def _format_message(self) -> str:
        if self.total == 0:
            return self.message
        pct = (self.current / self.total) * 100
        return f"{self.message} ({self.current}/{self.total} - {pct:.0f}%)"

    def start(self):
        """Start the progress spinner."""
        self.spinner.start()
        return self

    def update(self, current: int, item: Optional[str] = None):
        """Update progress counter and optional item description."""
        self.current = current
        msg = self._format_message()
        if item:
            msg += f" - {item}"
        self.spinner.update(msg)

    def increment(self, item: Optional[str] = None):
        """Increment counter by 1."""
        self.update(self.current + 1, item)

    def stop(self, final_message: Optional[str] = None):
        """Stop the progress spinner."""
        self.spinner.stop(final_message or f"{self.message} complete")

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self.stop()
        else:
            self.spinner.stop(f"Failed: {self.message}", "✗", c_red)
