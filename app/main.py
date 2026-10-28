"""`uvicorn app.main:app` entry point. Tests use `app.factory.create_app` with their own settings instead."""
from app.factory import create_app

app = create_app()
