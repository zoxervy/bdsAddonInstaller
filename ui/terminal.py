"""
Terminal UI components, ANSI color formatting, badges, and dashboard rendering.
"""
import os
import re
import shutil
import sys
import time
import threading
from typing import Optional


_COLOR_ENABLED = False


def enable_colors(log=None) -> bool:
    """Enable ANSI color. On Windows, enable VT mode through ctypes."""
    global _COLOR_ENABLED
    if not sys.stdout.isatty():
        return False
    if sys.platform == "win32":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            handle = k32.GetStdHandle(-11)
            if not k32.SetConsoleMode(handle, 7):
                return False
        except Exception:
            return False
    _COLOR_ENABLED = True
    if log:
        log.info("Terminal color: enabled")
    return True


def _c(code: str, text: str) -> str:
    """Wrap text with ANSI escape code when color is enabled."""
    return f"\033[{code}m{text}\033[0m" if _COLOR_ENABLED else text


# Basic 16-color palette
def c_green(t: str)  -> str: return _c("92", t)
def c_yellow(t: str) -> str: return _c("93", t)
def c_red(t: str)    -> str: return _c("91", t)
def c_cyan(t: str)   -> str: return _c("96", t)
def c_blue(t: str)   -> str: return _c("94", t)
def c_magenta(t: str)-> str: return _c("95", t)
def c_bold(t: str)   -> str: return _c("1",  t)
def c_gray(t: str)   -> str: return _c("90", t)
def c_white(t: str)  -> str: return _c("97", t)
def c_dim(t: str)    -> str: return _c("2",  t)

# 256-color extended palette for richer UI
def c_orange(t: str) -> str: return _c("38;5;208", t)
def c_purple(t: str) -> str: return _c("38;5;141", t)
def c_pink(t: str)   -> str: return _c("38;5;213", t)
def c_teal(t: str)   -> str: return _c("38;5;80", t)
def c_lime(t: str)   -> str: return _c("38;5;154", t)

# Status helpers with icons
def c_ok(t: str)     -> str: return c_green(f"✓ {t}")
def c_warn(t: str)   -> str: return c_yellow(f"⚠ {t}")
def c_err(t: str)    -> str: return c_red(f"✗ {t}")
def c_info(t: str)   -> str: return c_cyan(f"ℹ {t}")

# UI Icons
ICON_SUCCESS = "✓"
ICON_ERROR = "✗"
ICON_WARNING = "⚠"
ICON_INFO = "ℹ"
ICON_ARROW = "→"
ICON_BULLET = "•"
ICON_FOLDER = "📁"
ICON_FILE = "📄"
ICON_PACK = "📦"
ICON_WORLD = "🌍"
ICON_SERVER = "🎮"
ICON_INSTALL = "📥"
ICON_UNINSTALL = "📤"
ICON_REORDER = "🔄"
ICON_SEARCH = "🔍"
ICON_SETTINGS = "⚙"


def strip_ansi(text: str) -> str:
    return re.sub(r"\033\[[0-9;]*m", "", str(text))


def display_len(text) -> int:
    """Calculate display width of text, accounting for emoji and wide characters."""
    text = strip_ansi(str(text))
    width = 0
    for char in text:
        code = ord(char)
        # Emoji and wide characters (simplified check)
        if (
            0x1F300 <= code <= 0x1F9FF or  # Emoticons, symbols
            0x2600 <= code <= 0x26FF or    # Misc symbols
            0x2700 <= code <= 0x27BF or    # Dingbats
            0xFE00 <= code <= 0xFE0F or    # Variation selectors
            0x1F000 <= code <= 0x1FFFF      # Supplementary Unicode blocks
        ):
            width += 2
        else:
            width += 1
    return width


def terminal_width(default: int = 88) -> int:
    return max(60, min(110, shutil.get_terminal_size((default, 20)).columns))


def clip_text(text, max_len: int) -> str:
    text = str(text)
    if display_len(text) <= max_len:
        return text
    plain = strip_ansi(text)
    return plain[:max(0, max_len - 1)] + "…"


def pad_ansi(text, width: int) -> str:
    return str(text) + " " * max(0, width - display_len(text))


def short_path(path, max_len: int = 65) -> str:
    """Return a compact path for console output."""
    text = str(path)
    if len(text) <= max_len:
        return text
    return "…" + text[-(max_len - 1):]


def ui_badge(text: str, kind: str = "info") -> str:
    label = f" {str(text).strip()} "
    if kind in ("ok", "success"):
        return c_green(f"[{label}]")
    if kind in ("warn", "warning"):
        return c_yellow(f"[{label}]")
    if kind in ("err", "error", "danger"):
        return c_red(f"[{label}]")
    if kind == "muted":
        return c_gray(f"[{label}]")
    if kind == "accent":
        return c_magenta(f"[{label}]")
    return c_cyan(f"[{label}]")


def ui_rule(title: str = "", style: str = "single") -> str:
    """Draw a horizontal rule with optional title.

    Args:
        title: Optional title text to embed in the rule
        style: 'single', 'double', 'thick', or 'dotted'
    """
    width = terminal_width()
    chars = {
        "single": "─",
        "double": "═",
        "thick": "━",
        "dotted": "·",
    }
    char = chars.get(style, "─")
    if not title:
        return c_gray(char * width)
    line_len = max(8, width - display_len(title) - 4)
    return f"{c_bold(title)} {c_gray(char * line_len)}"


def c_divider(t: str = "", style: str = "single") -> str:
    return f"\n{ui_rule(t, style)}"


def ui_panel(title: str, rows=None, subtitle: str = "", kind: str = "info", style: str = "rounded") -> None:
    """Display a bordered panel with title, optional subtitle, and content rows.

    Args:
        title: Panel title
        rows: List of strings or (label, value) tuples
        subtitle: Optional subtitle below title
        kind: Color theme - 'info', 'ok', 'warn', 'err', 'danger', 'accent'
        style: Border style - 'rounded', 'double', 'heavy', 'simple'
    """
    rows = rows or []
    width = terminal_width()

    # Border styles
    borders = {
        "rounded": ("╭", "─", "╮", "│", "├", "┤", "╰", "╯"),
        "double":  ("╔", "═", "╗", "║", "╠", "╣", "╚", "╝"),
        "heavy":   ("┏", "━", "┓", "┃", "┣", "┫", "┗", "┛"),
        "simple":  ("┌", "─", "┐", "│", "├", "┤", "└", "┘"),
    }
    tl, h, tr, v, ml, mr, bl, br = borders.get(style, borders["rounded"])

    # Color schemes
    colors = {
        "ok": c_green,
        "success": c_green,
        "warn": c_yellow,
        "warning": c_yellow,
        "err": c_red,
        "error": c_red,
        "danger": c_red,
        "accent": c_magenta,
        "info": c_cyan,
    }
    border_color = colors.get(kind, c_cyan)

    # Top border
    print(border_color(tl + h * (width - 2) + tr))

    # Title
    print(border_color(v) + pad_ansi(f" {c_bold(title)}", width - 2) + border_color(v))

    # Subtitle
    if subtitle:
        print(border_color(v) + pad_ansi(f" {c_gray(clip_text(subtitle, width - 4))}", width - 2) + border_color(v))

    # Separator before content
    if rows:
        print(border_color(ml + h * (width - 2) + mr))

    # Content rows
    for row in rows:
        if isinstance(row, tuple):
            label, value = row
            content = f"  {c_gray(str(label) + ':')} {value}"
        else:
            content = f"  {row}"
        content = clip_text(content, width - 4)
        print(border_color(v) + pad_ansi(content, width - 2) + border_color(v))

    # Bottom border
    print(border_color(bl + h * (width - 2) + br))


def ui_box(content: str, title: str = "", kind: str = "info", style: str = "rounded", padding: int = 1) -> None:
    """Display a simple box with optional title and content.

    Args:
        content: Text content to display
        title: Optional title for the box
        kind: Color theme - 'info', 'ok', 'warn', 'err', 'danger', 'accent'
        style: Border style - 'rounded', 'double', 'heavy', 'simple'
        padding: Internal padding (0-2)
    """
    width = terminal_width()

    # Border styles
    borders = {
        "rounded": ("╭", "─", "╮", "│", "├", "┤", "╰", "╯"),
        "double":  ("╔", "═", "╗", "║", "╠", "╣", "╚", "╝"),
        "heavy":   ("┏", "━", "┓", "┃", "┣", "┫", "┗", "┛"),
        "simple":  ("┌", "─", "┐", "│", "├", "┤", "└", "┘"),
    }
    tl, h, tr, v, ml, mr, bl, br = borders.get(style, borders["rounded"])

    # Color schemes
    colors = {
        "ok": c_green, "success": c_green,
        "warn": c_yellow, "warning": c_yellow,
        "err": c_red, "error": c_red, "danger": c_red,
        "accent": c_magenta, "info": c_cyan,
    }
    border_color = colors.get(kind, c_cyan)

    # Top border
    if title:
        title_text = f" {title} "
        title_len = len(title_text)
        left_len = 2
        right_len = width - left_len - title_len - 2
        print(border_color(tl + h * left_len + title_text + h * right_len + tr))
    else:
        print(border_color(tl + h * (width - 2) + tr))

    # Padding lines
    for _ in range(padding):
        print(border_color(v) + " " * (width - 2) + border_color(v))

    # Content
    lines = content.split("\n")
    for line in lines:
        clipped = clip_text(line, width - 4 - padding * 2)
        padded = " " * padding + clipped
        print(border_color(v) + pad_ansi(padded, width - 2) + border_color(v))

    # Padding lines
    for _ in range(padding):
        print(border_color(v) + " " * (width - 2) + border_color(v))

    # Bottom border
    print(border_color(bl + h * (width - 2) + br))


def ui_separator(style: str = "single", char: str = None) -> None:
    """Print a horizontal separator line.

    Args:
        style: Line style - 'single', 'double', 'heavy', 'dotted', 'dashed'
        char: Custom character (overrides style)
    """
    width = terminal_width()
    chars = {
        "single": "─",
        "double": "═",
        "heavy": "━",
        "dotted": "·",
        "dashed": "- ",
    }

    if char:
        line = char * (width // len(char))
    else:
        line_char = chars.get(style, "─")
        line = line_char * width

    print(c_gray(line))


def ui_step(number: int, title: str, note: str = "") -> None:
    """Print a consistent step header."""
    print()
    print(f"{ui_badge(f'STEP {number}', 'accent')} {c_bold(title)}")
    if note:
        print(f"  {c_gray(note)}")
    else:
        print(f"  {c_gray('─' * max(12, terminal_width() - 4))}")


def ui_kv(label: str, value) -> None:
    """Print compact key/value rows for readable metadata."""
    print(f"  {c_gray(str(label) + ':')} {value}")


def ui_table(headers: list, rows: list, style: str = "simple") -> None:
    """Display a formatted table with headers and rows.

    Args:
        headers: List of column header strings
        rows: List of row data (each row is a list matching header count)
        style: Border style - 'simple', 'rounded', 'double', 'heavy', 'none'
    """
    if not headers or not rows:
        return

    width = terminal_width()
    num_cols = len(headers)

    # Calculate column widths
    col_widths = [len(str(h)) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            if i < num_cols:
                col_widths[i] = max(col_widths[i], display_len(str(cell)))

    # Adjust if total exceeds terminal width
    total_width = sum(col_widths) + (num_cols - 1) * 3 + 4
    if total_width > width:
        available = width - (num_cols - 1) * 3 - 4
        col_widths = [max(8, int(w * available / sum(col_widths))) for w in col_widths]

    # Border characters
    borders = {
        "rounded": ("╭", "─", "╮", "│", "├", "┤", "╰", "╯", "┬", "┴", "┼"),
        "double":  ("╔", "═", "╗", "║", "╠", "╣", "╚", "╝", "╦", "╩", "╬"),
        "heavy":   ("┏", "━", "┓", "┃", "┣", "┫", "┗", "┛", "┳", "┻", "╋"),
        "simple":  ("┌", "─", "┐", "│", "├", "┤", "└", "┘", "┬", "┴", "┼"),
        "none":    ("", "", "", "", "", "", "", "", "", "", ""),
    }
    tl, h, tr, v, ml, mr, bl, br, tm, bm, cm = borders.get(style, borders["simple"])

    if style != "none":
        # Top border
        segments = [h * (w + 2) for w in col_widths]
        print(c_gray(tl + tm.join(segments) + tr))

    # Headers
    header_cells = []
    for i, header in enumerate(headers):
        padded = pad_ansi(f" {c_bold(str(header))}", col_widths[i] + 2)
        header_cells.append(padded)

    if style != "none":
        print(c_gray(v) + c_gray(v).join(header_cells) + c_gray(v))
        # Header separator
        segments = [h * (w + 2) for w in col_widths]
        print(c_gray(ml + cm.join(segments) + mr))
    else:
        print("  ".join([pad_ansi(c_bold(str(h)), col_widths[i]) for i, h in enumerate(headers)]))
        print("  ".join([c_gray("─" * w) for w in col_widths]))

    # Data rows
    for row in rows:
        row_cells = []
        for i, cell in enumerate(row):
            if i < num_cols:
                cell_text = clip_text(str(cell), col_widths[i])
                padded = pad_ansi(f" {cell_text}", col_widths[i] + 2)
                row_cells.append(padded)

        if style != "none":
            print(c_gray(v) + c_gray(v).join(row_cells) + c_gray(v))
        else:
            print("  ".join([pad_ansi(str(cell), col_widths[i]) for i, cell in enumerate(row[:num_cols])]))

    if style != "none":
        # Bottom border
        segments = [h * (w + 2) for w in col_widths]
        print(c_gray(bl + bm.join(segments) + br))


def ui_list(items: list, style: str = "bullet", color_fn=None) -> None:
    """Display a formatted list with various bullet styles.

    Args:
        items: List of strings to display
        style: Bullet style - 'bullet', 'number', 'arrow', 'check', 'dash', 'none'
        color_fn: Optional color function to apply to each item
    """
    bullets = {
        "bullet": "•",
        "number": None,  # Special case
        "arrow": "→",
        "check": "✓",
        "dash": "─",
        "none": "",
    }

    bullet = bullets.get(style, "•")

    for i, item in enumerate(items):
        if style == "number":
            prefix = c_gray(f"{i + 1}.")
        elif bullet:
            prefix = c_gray(bullet)
        else:
            prefix = ""

        text = color_fn(str(item)) if color_fn else str(item)
        print(f"  {prefix} {text}" if prefix else f"  {text}")


def ui_option(number: str, label: str, hint: str = "") -> None:
    """Print a numbered menu option."""
    key_kind = "danger" if str(number) == "0" else "info"
    key = ui_badge(str(number), key_kind)
    suffix = f"  {c_gray(hint)}" if hint else ""
    print(f"  {key} {label}{suffix}")


def ui_status(kind: str, text: str) -> None:
    """Print a high-signal status line."""
    badge_map = {"ok": "OK", "warn": "WARN", "err": "ERROR", "info": "INFO"}
    badge_kind = {"ok": "ok", "warn": "warn", "err": "danger", "info": "info"}.get(kind, "info")
    print(f"  {ui_badge(badge_map.get(kind, 'INFO'), badge_kind)} {text}")


def ui_alert(message: str, kind: str = "info", title: str = "", style: str = "rounded") -> None:
    """Display a prominent alert box with icon and message.

    Args:
        message: Alert message text
        kind: Alert type - 'info', 'success', 'warning', 'error', 'danger'
        title: Optional alert title
        style: Border style - 'rounded', 'double', 'heavy', 'simple'
    """
    width = terminal_width()

    # Icons and colors by type
    alert_styles = {
        "info": (ICON_INFO, c_cyan, "INFO"),
        "success": (ICON_SUCCESS, c_green, "SUCCESS"),
        "ok": (ICON_SUCCESS, c_green, "SUCCESS"),
        "warning": (ICON_WARNING, c_yellow, "WARNING"),
        "warn": (ICON_WARNING, c_yellow, "WARNING"),
        "error": (ICON_ERROR, c_red, "ERROR"),
        "err": (ICON_ERROR, c_red, "ERROR"),
        "danger": (ICON_ERROR, c_red, "DANGER"),
    }

    icon, color_fn, default_title = alert_styles.get(kind, alert_styles["info"])
    display_title = title or default_title

    # Border styles
    borders = {
        "rounded": ("╭", "─", "╮", "│", "╰", "╯"),
        "double":  ("╔", "═", "╗", "║", "╚", "╝"),
        "heavy":   ("┏", "━", "┓", "┃", "┗", "┛"),
        "simple":  ("┌", "─", "┐", "│", "└", "┘"),
    }
    tl, h, tr, v, bl, br = borders.get(style, borders["rounded"])

    # Top border
    print(color_fn(tl + h * (width - 2) + tr))

    # Title with icon
    title_line = f" {icon} {c_bold(display_title)}"
    print(color_fn(v) + pad_ansi(title_line, width - 2) + color_fn(v))

    # Message
    lines = message.split("\n")
    for line in lines:
        clipped = clip_text(line, width - 6)
        content = f"   {clipped}"
        print(color_fn(v) + pad_ansi(content, width - 2) + color_fn(v))

    # Bottom border
    print(color_fn(bl + h * (width - 2) + br))


def ui_card(title: str, content: str, footer: str = "", kind: str = "info", style: str = "rounded") -> None:
    """Display a card-style box with title, content, and optional footer.

    Args:
        title: Card title
        content: Main content text
        footer: Optional footer text
        kind: Color theme - 'info', 'ok', 'warn', 'err', 'danger', 'accent'
        style: Border style - 'rounded', 'double', 'heavy', 'simple'
    """
    width = terminal_width()

    # Border styles
    borders = {
        "rounded": ("╭", "─", "╮", "│", "├", "┤", "╰", "╯"),
        "double":  ("╔", "═", "╗", "║", "╠", "╣", "╚", "╝"),
        "heavy":   ("┏", "━", "┓", "┃", "┣", "┫", "┗", "┛"),
        "simple":  ("┌", "─", "┐", "│", "├", "┤", "└", "┘"),
    }
    tl, h, tr, v, ml, mr, bl, br = borders.get(style, borders["rounded"])

    # Color schemes
    colors = {
        "ok": c_green, "success": c_green,
        "warn": c_yellow, "warning": c_yellow,
        "err": c_red, "error": c_red, "danger": c_red,
        "accent": c_magenta, "info": c_cyan,
    }
    border_color = colors.get(kind, c_cyan)

    # Top border
    print(border_color(tl + h * (width - 2) + tr))

    # Title
    title_line = f" {c_bold(title)}"
    print(border_color(v) + pad_ansi(title_line, width - 2) + border_color(v))

    # Separator
    print(border_color(ml + h * (width - 2) + mr))

    # Content
    lines = content.split("\n")
    for line in lines:
        clipped = clip_text(line, width - 6)
        content_line = f"  {clipped}"
        print(border_color(v) + pad_ansi(content_line, width - 2) + border_color(v))

    # Footer
    if footer:
        print(border_color(ml + h * (width - 2) + mr))
        footer_line = f" {c_gray(footer)}"
        print(border_color(v) + pad_ansi(footer_line, width - 2) + border_color(v))

    # Bottom border
    print(border_color(bl + h * (width - 2) + br))


def ui_menu(title: str, rows=None, subtitle: str = "") -> None:
    print(c_divider(title))
    if subtitle:
        print(f"  {c_gray(subtitle)}")
    for row in rows or []:
        ui_kv(*row)


def clear_screen() -> None:
    """Clear the interactive picker screen without appending repeated menus."""
    if not sys.stdout.isatty():
        return
    if sys.platform == "win32" and not _COLOR_ENABLED:
        os.system("cls")
        return
    print("\033[2J\033[H", end="")


def print_progress(current: int, total: int, label: str = "", bar_width: int = 28, show_label: bool = False) -> None:
    """Show a progress bar on the same line using carriage-return overwrite."""
    if total == 0:
        return
    width = terminal_width()
    suffix_width = 34 if show_label and label else 18
    bar_width = max(12, min(bar_width, width - suffix_width))
    pct = current / total
    done = int(bar_width * pct)

    # Gradient progress bar with multiple shades
    bar_chars = {
        "full": "█",
        "seven_eighths": "▉",
        "three_quarters": "▊",
        "five_eighths": "▋",
        "half": "▌",
        "three_eighths": "▍",
        "quarter": "▎",
        "eighth": "▏",
        "empty": "░",
    }

    # Build smooth gradient bar
    filled = bar_chars["full"] * done
    empty = bar_chars["empty"] * (bar_width - done)
    bar = filled + empty

    # Color based on progress
    if pct < 0.33:
        bar_str = c_red(bar) if _COLOR_ENABLED else bar
    elif pct < 0.66:
        bar_str = c_yellow(bar) if _COLOR_ENABLED else bar
    elif pct < 1.0:
        bar_str = c_cyan(bar) if _COLOR_ENABLED else bar
    else:
        bar_str = c_green(bar) if _COLOR_ENABLED else bar

    suffix = ""
    if show_label and label:
        label_str = clip_text(label, max(12, width - bar_width - 24))
        suffix = f" {c_gray(label_str) if _COLOR_ENABLED else label_str}"
    line = f"    {ui_badge('WORK', 'accent')} [{bar_str}] {pct:5.1%} ({current}/{total}){suffix}"
    sys.stdout.write("\r" + line + " " * max(0, width - display_len(line)))
    sys.stdout.flush()
    if current >= total:
        sys.stdout.write("\n")
        sys.stdout.flush()


class UserExit(KeyboardInterrupt):
    """Raised when the user chooses an explicit exit/cancel option."""


EXIT_CHOICES = {"0", "q", "quit", "exit", "cancel", "x"}


def is_exit_choice(value) -> bool:
    return str(value or "").strip().lower() in EXIT_CHOICES


def raise_if_exit(value) -> None:
    if is_exit_choice(value):
        raise UserExit


def ask(prompt, default=None, allow_exit=True):
    suffix = f" {c_gray('[' + str(default) + ']')}" if default else ""
    try:
        value = input(f"  {prompt}{suffix}: ").strip()
    except EOFError:
        raise UserExit
    if value and allow_exit:
        raise_if_exit(value)
    return value or default


def yes_no(prompt, default=True, allow_exit=True):
    d = "Y/n/q" if default else "y/N/q"
    while True:
        try:
            value = input(f"  {prompt} {c_gray('[' + d + ']')}: ").strip().lower()
        except EOFError:
            raise UserExit
        if value and allow_exit:
            raise_if_exit(value)
        if not value:
            return default
        if value in ("y", "yes"):
            return True
        if value in ("n", "no"):
            return False
        ui_status("warn", "Answer y/n, or q to cancel.")


def ui_help(*items) -> None:
    parts = [c_gray(str(i)) for i in items]
    print("  " + "  •  ".join(parts))


def plural(count: int, singular: str, plural_word=None) -> str:
    if count == 1:
        word = singular
    elif plural_word:
        word = plural_word
    elif singular.endswith("y") and not singular.endswith(("ay", "ey", "oy", "uy")):
        word = singular[:-1] + "ies"
    else:
        word = singular + "s"
    return f"{count} {word}"


def ui_banner(log_file, dry_run=False, force_delete=False) -> None:
    """Print the app banner and current runtime mode."""
    rows = [
        ("Author", "@zoxervy · Bedrock Addon Manager"),
        ("Safety", "Automatic backups before write · Safe ZIP/Tar extraction"),
        ("Log File", log_file.resolve() if log_file else "Disabled (dry-run mode)"),
    ]
    modes = []
    if dry_run:
        modes.append(ui_badge("DRY-RUN", "warn"))
    if force_delete:
        modes.append(ui_badge("FORCE DELETE", "danger"))
    if modes:
        rows.append(("Mode", " ".join(modes)))
    print()
    ui_panel(
        "🎮 Bedrock Addon Installer",
        rows,
        "Manage, install, reorder, and uninstall Minecraft Bedrock addons safely",
        "warn" if force_delete else "info",
        "double" if force_delete else "rounded",
    )
def ui_phase(label: str, detail: str = "") -> None:
    """Print an archive processing phase."""
    suffix = f" {c_gray(detail)}" if detail else ""
    print(f"\n  {ui_badge('PHASE', 'accent')} {c_bold(label)}{suffix}")


def ui_subitem(label: str, value: str = "") -> None:
    """Print an indented detail row inside a phase."""
    suffix = f" {value}" if value else ""
    print(f"    {c_gray('•')} {label}{suffix}")


def ui_pause(prompt: str = "Press Enter to continue...") -> None:
    """Pause execution until user presses Enter."""
    input(f"  {c_gray(prompt)}")



def _tick(cond: bool) -> str:
    """Check/cross symbol with color when available."""
    if _COLOR_ENABLED:
        return c_green("[\u2713]") if cond else c_gray("[ ]")
    return "[✓]" if cond else "[ ]"


def ui_pack_presence(label: str, included: bool) -> None:
    """Print pack presence with a green label when included."""
    label_text = c_green(label) if included else c_gray(label)
    value = _tick(True) if included else c_gray("not included")
    print(f"  {label_text}: {value}")


class Spinner:
    """Animated spinner for long-running operations.

    Usage:
        with Spinner("Loading data..."):
            # do work
            pass

        # Or manually:
        spinner = Spinner("Processing...")
        spinner.start()
        # do work
        spinner.stop("Done!")
    """

    FRAMES = {
        "dots": ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"],
        "line": ["-", "\\", "|", "/"],
        "arrow": ["←", "↖", "↑", "↗", "→", "↘", "↓", "↙"],
        "box": ["◰", "◳", "◲", "◱"],
        "circle": ["◐", "◓", "◑", "◒"],
        "bounce": ["⠁", "⠂", "⠄", "⠂"],
        "pulse": ["∙∙∙", "●∙∙", "∙●∙", "∙∙●", "∙∙∙"],
        "arc": ["◜", "◠", "◝", "◞", "◡", "◟"],
    }

    def __init__(self, message: str = "Working...", style: str = "dots", color_fn=None):
        """Initialize spinner.

        Args:
            message: Status message to display
            style: Animation style - 'dots', 'line', 'arrow', 'box', 'circle', 'bounce', 'pulse', 'arc'
            color_fn: Optional color function (e.g., c_cyan)
        """
        self.message = message
        self.frames = self.FRAMES.get(style, self.FRAMES["dots"])
        self.color_fn = color_fn or c_cyan
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._frame_idx = 0

    def _animate(self):
        """Animation loop running in background thread."""
        width = terminal_width()
        while not self._stop_event.is_set():
            frame = self.frames[self._frame_idx % len(self.frames)]
            colored_frame = self.color_fn(frame) if _COLOR_ENABLED else frame
            line = f"  {colored_frame} {self.message}"
            sys.stdout.write("\r" + line + " " * max(0, width - display_len(line)))
            sys.stdout.flush()
            self._frame_idx += 1
            time.sleep(0.1)

    def start(self):
        """Start the spinner animation."""
        if not sys.stdout.isatty():
            # Non-TTY: just print the message once
            print(f"  {self.message}")
            return

        self._stop_event.clear()
        self._thread = threading.Thread(target=self._animate, daemon=True)
        self._thread.start()

    def stop(self, final_message: str = ""):
        """Stop the spinner and optionally print a final message.

        Args:
            final_message: Optional completion message to display
        """
        if self._thread and self._thread.is_alive():
            self._stop_event.set()
            self._thread.join(timeout=0.5)

        # Clear the spinner line
        width = terminal_width()
        sys.stdout.write("\r" + " " * width + "\r")

        if final_message:
            print(f"  {final_message}")

        sys.stdout.flush()

    def update(self, message: str):
        """Update the spinner message while it's running.

        Args:
            message: New message to display
        """
        self.message = message

    def __enter__(self):
        """Context manager entry."""
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit."""
        if exc_type is None:
            self.stop(c_ok("Complete"))
        else:
            self.stop(c_err("Failed"))
        return False


def ui_spinner(message: str, style: str = "dots", color_fn=None) -> Spinner:
    """Create and return a Spinner instance.

    Args:
        message: Status message to display
        style: Animation style - 'dots', 'line', 'arrow', 'box', 'circle', 'bounce', 'pulse', 'arc'
        color_fn: Optional color function (e.g., c_cyan)

    Returns:
        Spinner instance (use as context manager or call start/stop manually)

    Example:
        with ui_spinner("Loading..."):
            time.sleep(2)
    """
    return Spinner(message, style, color_fn)
