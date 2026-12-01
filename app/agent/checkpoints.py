from contextlib import contextmanager

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.sqlite import SqliteSaver

from app.backend.db.connection import connect
from app.backend.db.database import Database


def setup_checkpoints(connection):
    PostgresSaver(connection).setup()


@contextmanager
def conversation_checkpointer(db: Database):
    if db.dsn:
        # Keep the saver on its own autocommit connection with its original driver options.
        with connect(db.dsn, autocommit=True, prepare_threshold=0, connect_timeout=None) as connection:
            yield PostgresSaver(connection)
    else:
        with SqliteSaver.from_conn_string(str(db.path)) as checkpointer:
            yield checkpointer
