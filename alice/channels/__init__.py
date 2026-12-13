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
