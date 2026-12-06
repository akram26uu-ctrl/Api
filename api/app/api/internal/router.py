from fastapi import APIRouter
from app.api.internal.admin import router as admin_router
from app.api.internal.merchants import router as merchants_router

router = APIRouter(prefix="/internal/v1")
router.include_router(merchants_router)
router.include_router(admin_router)
