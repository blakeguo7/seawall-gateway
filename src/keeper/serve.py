"""How the program is started: ``uvicorn --factory keeper.serve:app``."""

import logging

from fastapi import FastAPI

from keeper.app import create_app


def app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return create_app()
