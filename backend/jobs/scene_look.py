"""The plan's look is shared by all of an ad's picture and clip requests."""

from .models import Job


def with_ad_look(job: Job, prompt: str) -> str:
    return f"{prompt}\n\n{job.look}" if job.look else prompt
