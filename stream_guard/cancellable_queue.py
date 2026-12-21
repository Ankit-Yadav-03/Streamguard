import asyncio


async def cancellable_get(*, queue: asyncio.Queue, cancel_event: asyncio.Event):
    """
    Await one item from queue OR cancellation, whichever happens first.

    Semantics:
    - If an item is already available when the wait completes, it is returned
      (already-committed data is not dropped).
    - Otherwise, if cancellation wins, raises asyncio.CancelledError. Callers
      must stop pulling new work after cancellation (fail-closed against
      further token generation).
    """
    get_task = asyncio.create_task(queue.get())
    cancel_task = asyncio.create_task(cancel_event.wait())

    try:
        done, _ = await asyncio.wait(
            {get_task, cancel_task},
            return_when=asyncio.FIRST_COMPLETED,
        )

        if get_task in done and not get_task.cancelled():
            return get_task.result()

        if cancel_task in done:
            raise asyncio.CancelledError("Cancelled while waiting for queue item")

        return get_task.result()

    finally:
        for task in (get_task, cancel_task):
            if not task.done():
                task.cancel()
        # Await cancelled helper tasks so no pending tasks leak.
        for task in (get_task, cancel_task):
            if task.cancelled() or not task.done():
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
