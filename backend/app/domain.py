"""Project, storyboard and export routes."""

from fastapi import APIRouter

from app.material_exports.bundle import router as bundle_router
from app.material_exports.export_routes import router as export_routes_router
from app.storyboards.creation import router as creation_router
from app.storyboards.line_generation import router as line_generation_router
from app.storyboards.line_routes import router as line_routes_router
from app.storyboards.outline_routes import router as outline_routes_router
from app.workspace.cast import router as cast_router
from app.workspace.characters import router as characters_router
from app.workspace.projects import router as projects_router
from app.workspace.tasks import router as tasks_router
from app.workspace.usage import router as usage_router

router = APIRouter()
router.include_router(projects_router)
router.include_router(creation_router)
router.include_router(tasks_router)
router.include_router(outline_routes_router)
router.include_router(characters_router)
router.include_router(cast_router)
router.include_router(line_routes_router)
router.include_router(line_generation_router)
router.include_router(usage_router)
router.include_router(bundle_router)
router.include_router(export_routes_router)
