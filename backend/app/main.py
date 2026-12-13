"""Application entry point."""

from fastapi import FastAPI

from app.admin import router as admin_router
from app.ai import router as ai_router
from app.auth import router as auth_router
from app.files import router as files_router
from app.frames import router as frames_router
from app.note_sources import router as sources_router
from app.notes import router as notes_router
from app.playback import router as playback_router
from app.settings import router as settings_router
from app.tasks import router as tasks_router
from app.templates import router as templates_router
from app.user_models import router as user_models_router
from app.video_jobs import lifespan, router as video_router
from app.vision import router as vision_router

app = FastAPI(title="灵感笔记 API", version="0.1.0", lifespan=lifespan)
app.include_router(video_router)
app.include_router(admin_router)
app.include_router(ai_router)
app.include_router(auth_router)
app.include_router(files_router)
app.include_router(frames_router)
app.include_router(vision_router)
app.include_router(notes_router)
app.include_router(sources_router)
app.include_router(playback_router)
app.include_router(settings_router)
app.include_router(tasks_router)
app.include_router(templates_router)
app.include_router(user_models_router)


@app.get("/api/health", tags=["health"])
async def health_check() -> dict[str, str]:
    """Report that the API process is running."""
    return {"status": "ok"}
