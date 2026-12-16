"""HTTP API: uvicorn api:app --host 127.0.0.1 --port 8503

The demo tokens stand in for a real login. The customer is always taken from the token,
never from the request body or the chat text.
"""
import os
import re
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Path
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel, Field, StrictBool

from support import __version__
from support.agent import Conversation, build
from support.planners import from_environment
from support.store import Store

TOKENS = {"demo-an": "an", "demo-binh": "binh"}
bearer = HTTPBearer(auto_error=False)


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=1000, pattern=r"\S")


class Answer(BaseModel):
    approved: StrictBool


def create_app(folder: str | None = None, planner=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        data = folder or os.environ.get("DATA_DIR", ".data")
        os.makedirs(data, exist_ok=True)
        with SqliteSaver.from_conn_string(os.path.join(data, "threads.db")) as saver:
            app.state.graph = build(Store(os.path.join(data, "shop.db")), planner or from_environment(), saver)
            yield

    app = FastAPI(title="VietSupport Copilot", version=__version__, lifespan=lifespan)

    def customer(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> str:
        name = TOKENS.get(credentials.credentials) if credentials else None
        if name is None:
            raise HTTPException(401, "Thiếu hoặc sai token. Bản demo dùng demo-an hoặc demo-binh.")
        return name

    def conversation(name: Annotated[str, Depends(customer)],
                     thread: Annotated[str, Path(pattern=re.compile(r"^[\w-]{1,40}$").pattern)]) -> Conversation:
        return Conversation(app.state.graph, name, thread)

    Thread = Annotated[Conversation, Depends(conversation)]

    @app.get("/health")
    def health():
        return {"status": "ok", "version": __version__}

    @app.get("/threads/{thread}")
    def read(chat: Thread):
        return chat.view()

    @app.post("/threads/{thread}/messages")
    def send(chat: Thread, body: Message):
        try:
            return chat.say(body.text)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None

    @app.post("/threads/{thread}/confirmation")
    def confirm(chat: Thread, body: Answer):
        try:
            return chat.confirm(body.approved)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None

    return app


app = create_app()
