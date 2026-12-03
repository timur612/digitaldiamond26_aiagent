import asyncio
import json
import logging
from threading import Event

from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from app.agent.progress import report_to

LOG = logging.getLogger(__name__)


def accepts_events(request):
    return any(item.split(";", 1)[0].strip().lower() == "text/event-stream"
               for item in request.headers.get("accept", "").split(","))


def agent_stream(compute, error_details):
    async def events():
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()
        disconnected = Event()

        def emit(event):
            if not disconnected.is_set():
                loop.call_soon_threadsafe(queue.put_nowait, event)

        def run():
            try:
                with report_to(emit):
                    result = jsonable_encoder(compute())
                emit({"type": "result", "result": result})
            except Exception as exc:
                details = error_details(exc)
                if details is None:
                    LOG.error("Agent stream failed (%s)", type(exc).__name__)
                    details = 500, "Не удалось выполнить запрос"
                status, message = details
                emit({"type": "error", "status": status, "message": message})

        worker = asyncio.create_task(run_in_threadpool(run))
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), 15)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                if event["type"] in {"result", "error"}:
                    break
        finally:
            disconnected.set()
            # The worker may finish saving a draft or releasing a conversation lease.
            if worker.done():
                worker.result()

    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no", "Vary": "Accept",
    })
