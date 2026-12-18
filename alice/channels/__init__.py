import html
import re


class DeliveryError(Exception):
    """A message couldn't be delivered. permanent=True means retrying won't help (e.g. user blocked the bot)."""

    def __init__(self, message: str, permanent: bool = False):
        super().__init__(message)
        self.permanent = permanent


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Split long text into chunks under the platform limit, preferring paragraph breaks."""
    text = text or ""
    if len(text) <= limit:
        return [text] if text else []
    chunks, current = [], ""
    for para in text.split("\n\n"):
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
        while len(para) > limit:
            chunks.append(para[:limit])
            para = para[limit:]
        current = para
    if current:
        chunks.append(current)
    return chunks


# --- Formatting -------------------------------------------------------------------------------
# Alice writes plain text with two light marks: **Section** for a heading, and commands in double
# quotes ("find", "daily 08:00"). Each channel turns them into its own formatting.

COMMAND_WORDS = (
    "find|daily|proposal|email|portfolio|applied|profile|update|practice|timezone|privacy|reset|forget me|"
    "help|menu|end|start|no portfolio|jobs|search"
)
QUOTED_COMMAND = re.compile(r'"((?:%s)\b[^"\n]{0,60})"' % COMMAND_WORDS, re.IGNORECASE)
LABEL = re.compile(r"^(Headline|About|Key skills|Highlights|Roles to target|Next steps|Tips|Subject|"
                   r"What they do|What they need|How your CV fits|Gaps to address|Gaps):", re.MULTILINE)
BOLD = re.compile(r"\*\*([^*\n]+)\*\*")


TELEGRAM_LIMIT = 4096


def telegram_chunks(text: str, limit: int = 3500) -> list[str]:
    """Split for Telegram so each chunk still fits after it becomes HTML: escaping turns & into &amp;
    and < into &lt;, so a chunk of 3500 characters can grow past Telegram's 4096 limit."""
    out = []
    for chunk in split_message(text, limit):
        if len(telegram_html(chunk)) <= TELEGRAM_LIMIT or limit <= 500:
            out.append(chunk)
        else:
            out += telegram_chunks(chunk, limit // 2)
    return out


def mask_id(chat_id: str) -> str:
    """'2348031234567' -> '...4567': enough to tell users apart in the logs without logging phone numbers."""
    chat_id = str(chat_id or "")
    channel, sep, number = chat_id.rpartition(":")
    return f"{channel}{sep}...{number[-4:]}" if len(number) > 4 else chat_id


def telegram_html(text: str) -> str:
    """Telegram HTML: bold headings, profile labels and commands, bullet dots. One font throughout."""
    out = html.escape(text or "", quote=False)
    out = BOLD.sub(r"<b>\1</b>", out)
    out = LABEL.sub(r"<b>\1:</b>", out)
    out = QUOTED_COMMAND.sub(r'"<b>\1</b>"', out)
    out = re.sub(r"^- ", "• ", out, flags=re.MULTILINE)
    return out


def whatsapp_text(text: str) -> str:
    """WhatsApp: *bold* headings and labels, bullet dots. Commands keep their quotes."""
    out = BOLD.sub(r"*\1*", text or "")
    out = LABEL.sub(r"*\1:*", out)
    return re.sub(r"^- ", "• ", out, flags=re.MULTILINE)


def plain_text(text: str) -> str:
    """For the terminal and anything else without formatting."""
    return BOLD.sub(r"\1", text or "")
