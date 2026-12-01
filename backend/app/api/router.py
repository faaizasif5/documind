from fastapi import APIRouter

from app.api.routes import api_keys, chat, documents, health, search

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(documents.router)
api_router.include_router(chat.router)
api_router.include_router(search.router)
api_router.include_router(api_keys.router)
