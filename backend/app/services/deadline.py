"""One time limit for a whole chat question, covering the work before and during the stream."""

import asyncio
from collections.abc import AsyncIterator, Sequence


class Deadline:
    """A fixed moment on the running event loop's clock. Create it inside a coroutine."""

    def __init__(self, seconds: float) -> None:
        self.at = asyncio.get_running_loop().time() + seconds

    def remaining(self) -> float:
        return max(0.0, self.at - asyncio.get_running_loop().time())


async def stream_until(
    events: AsyncIterator[str], deadline: Deadline, *, on_timeout: Sequence[str]
) -> AsyncIterator[str]:
    """Pass ``events`` through until ``deadline``, then stop them and yield ``on_timeout``.

    Each item gets its own wait: a single ``asyncio.timeout`` block can't safely span the
    ``yield``s of an async generator.
    """
    while True:
        try:
            event = await asyncio.wait_for(anext(events), deadline.remaining())
        except StopAsyncIteration:
            return
        except TimeoutError:
            for event in on_timeout:
                yield event
            return
        yield event
