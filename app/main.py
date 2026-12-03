from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime
from threading import Event, Thread

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import Response
from langchain_core.runnables import RunnableConfig
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.concurrency import run_in_threadpool

from .agent.actions import create_action_graph
from .agent.checkpoints import conversation_checkpointer, setup_checkpoints
from .agent.conversation import create_conversation_graph
from .agent.gateway import LLM
from .agent.intent import routing_model
from .backend.api.http import register_routes
from .backend.clock import lesson_time
from .backend.db.database import Database
from .backend.services import exports, material_index
from .observability import METRICS, agent_tracer
from .rag.indexing import embeddings, vector_index

__all__ = ["app", "create_app"]


def create_app(
    db: Database | None = None, model: Callable[[], LLM] = LLM, *,
    router: Callable[[], LLM] = routing_model,
    agent_config: Callable[[], RunnableConfig] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    load_dotenv()
    db = db if db is not None else Database()
    graph = create_action_graph(db, model)
    current_time = clock or lesson_time

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.initialize(setup_checkpoints=setup_checkpoints)
        hybrid = db.dsn and vector_index.enabled()
        if hybrid:
            await run_in_threadpool(vector_index.preload_models)
        elif db.dsn and (semantic_model := embeddings.semantic_model()):
            await run_in_threadpool(embeddings.encoder, semantic_model)

        with conversation_checkpointer(db) as checkpointer, agent_tracer() as tracer:
            app.state.agent_tracer = tracer
            app.state.conversation_graph = create_conversation_graph(db, model, graph, checkpointer, router=router)
            stop = Event()
            workers = [Thread(target=exports.run_export_worker, args=(db, stop), daemon=True, name="pptx-worker")]
            if hybrid:
                workers.append(Thread(target=material_index.run_worker, args=(db, stop), daemon=True, name="qdrant-worker"))
            for worker in workers:
                worker.start()
            try:
                yield
            finally:
                stop.set()
                for worker in workers:
                    worker.join(timeout=6)

    app = FastAPI(title="Lectra AI", lifespan=lifespan)

    @app.get("/metrics", include_in_schema=False)
    def metrics():
        return Response(generate_latest(METRICS), media_type=CONTENT_TYPE_LATEST)

    register_routes(app, db, model, graph, agent_config=agent_config, current_time=current_time)
    return app


app = create_app()
