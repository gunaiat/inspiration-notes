"""Application entry point."""

from fastapi import FastAPI

from app.admin import router as admin_router
from app.ai import router as ai_router
from app.annotations import router as annotations_router
from app.auth import router as auth_router
from app.courses import router as courses_router
from app.courses_summary import router as course_summary_router
from app.flashcards import router as flashcards_router
from app.knowledge import router as knowledge_router
from app.knowledge_links import router as knowledge_links_router
from app.linked_subtitles import router as linked_subtitles_router
from app.local_media import router as local_media_router
from app.note_analysis import router as analysis_router
from app.note_chat import router as chat_router
from app.note_edit import router as edit_router
from app.note_sources import router as sources_router
from app.note_versions import router as versions_router
from app.notes import router as notes_router
from app.organization import router as organization_router
from app.practice import router as practice_router
from app.settings import router as settings_router
from app.study_generation import router as study_router
from app.tasks import router as tasks_router
from app.templates import router as templates_router
from app.user_models import router as user_models_router
from app.video_batches import router as batches_router
from app.video_jobs import lifespan, router as video_router
from app.video_preferences import router as preferences_router
from app.video_preview import router as preview_router

app = FastAPI(title="灵感笔记 API", version="0.1.0", lifespan=lifespan)
app.include_router(video_router)
app.include_router(linked_subtitles_router)
app.include_router(local_media_router)
app.include_router(preferences_router)
app.include_router(batches_router)
app.include_router(preview_router)
app.include_router(analysis_router)
app.include_router(chat_router)
app.include_router(edit_router)
app.include_router(versions_router)
app.include_router(admin_router)
app.include_router(ai_router)
app.include_router(annotations_router)
app.include_router(study_router)
app.include_router(flashcards_router)
app.include_router(practice_router)
app.include_router(auth_router)
app.include_router(courses_router)
app.include_router(course_summary_router)
app.include_router(knowledge_router)
app.include_router(knowledge_links_router)
app.include_router(organization_router)
app.include_router(notes_router)
app.include_router(sources_router)
app.include_router(settings_router)
app.include_router(tasks_router)
app.include_router(templates_router)
app.include_router(user_models_router)


@app.get("/api/health", tags=["health"])
async def health_check() -> dict[str, str]:
    """Report that the API process is running."""
    return {"status": "ok"}
