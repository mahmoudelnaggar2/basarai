from enum import Enum


class KitStatusEnum(str, Enum):
    not_started = "not_started"
    in_progress = "in_progress"
    complete = "complete"


def missing_answers(tone: str | None, audience: str | None, colors: list[str]) -> list[str]:
    """The answers a Brand Kit still needs to be complete. The others are optional."""
    answers = {"tone": tone, "audience": audience, "colors": colors or None}
    return [name for name, answer in answers.items() if answer is None]


def derive_status(
    tagline: str | None,
    tone: str | None,
    audience: str | None,
    colors: list[str],
    avoid_words: str | None,
) -> KitStatusEnum:
    if not missing_answers(tone, audience, colors):
        return KitStatusEnum.complete
    if (
        tagline is None
        and tone is None
        and audience is None
        and len(colors) == 0
        and avoid_words is None
    ):
        return KitStatusEnum.not_started
    return KitStatusEnum.in_progress


def derive_summary(
    brand_name: str,
    tagline: str | None,
    tone: str | None,
    audience: str | None,
    colors: list[str],
    avoid_words: str | None,
) -> str | None:
    if (
        tagline is None
        and tone is None
        and audience is None
        and len(colors) == 0
        and avoid_words is None
    ):
        return None
    lines = [
        f"Brand: {brand_name}",
        f"Tagline: {tagline or 'None specified'}",
        f"Tone: {tone or 'None specified'}",
        f"Audience: {audience or 'None specified'}",
        f"Colors: {', '.join(colors) if colors else 'None specified'}",
        f"Avoid: {avoid_words or 'None specified'}",
    ]
    return "\n".join(lines)
