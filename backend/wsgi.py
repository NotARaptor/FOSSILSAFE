"""WSGI entrypoint for production servers."""

from backend.lto_backend_main import initialize_backend

app = initialize_backend()
