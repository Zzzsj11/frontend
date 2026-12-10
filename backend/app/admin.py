"""Administration API routes."""

from fastapi import APIRouter

from app.admin_routes.billing import router as billing_router
from app.admin_routes.catalog import router as catalog_router
from app.admin_routes.comparisons import router as comparisons_router
from app.admin_routes.errors import router as errors_router
from app.admin_routes.job_management import router as job_management_router
from app.admin_routes.kling_lab import router as kling_lab_router
from app.admin_routes.logs import router as logs_router
from app.admin_routes.optimization import router as optimization_router
from app.admin_routes.options import router as options_router
from app.admin_routes.overview import router as overview_router
from app.admin_routes.prompt_templates import router as prompt_templates_router
from app.admin_routes.public_models import router as public_router
from app.admin_routes.runninghub_lab import router as runninghub_lab_router
from app.admin_routes.songs import router as songs_router
from app.admin_routes.users import router as users_router

router = APIRouter()
router.include_router(errors_router)
router.include_router(users_router)
router.include_router(comparisons_router)
router.include_router(overview_router)
router.include_router(job_management_router)
router.include_router(billing_router)
router.include_router(catalog_router)
router.include_router(logs_router)
router.include_router(prompt_templates_router)
router.include_router(songs_router)
router.include_router(options_router)
router.include_router(optimization_router)
router.include_router(runninghub_lab_router)
router.include_router(kling_lab_router)

__all__ = ["router", "public_router"]
