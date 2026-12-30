"""How the program is started: ``uvicorn --factory gateway.serve:app``."""

import logging

from fastapi import FastAPI

from gateway.app import create_app


def app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return create_app()
