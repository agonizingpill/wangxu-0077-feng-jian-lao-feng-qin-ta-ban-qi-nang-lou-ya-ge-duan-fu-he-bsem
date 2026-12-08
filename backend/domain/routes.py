"""Expose the organ maintenance system's two operational interfaces."""
from fastapi import APIRouter

from domain import bench_routes, review_routes

router = APIRouter()
router.include_router(bench_routes.router)
router.include_router(review_routes.router)
