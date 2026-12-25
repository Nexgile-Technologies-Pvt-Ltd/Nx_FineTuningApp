"""The routes of the two comparisons: precisions, and a student with its teacher."""

from __future__ import annotations

from fastapi import APIRouter

from nx_engine.core.types import Id

from .compare import precisions, teachers
from .compare.views import Precisions, StudentAndTeacher
from .service import current

router = APIRouter()


@router.get("/lines/{line_id}/precisions", openapi_extra={"x-right": "look"})
def get_precisions(line_id: Id, version_id: Id | None = None) -> Precisions:
    """Return memory, speed and score of a version and of its smaller builds.

    Without `version_id` it is the newest version that has smaller builds.
    """
    return precisions.read(current(), line_id, version_id)


@router.get("/lines/{line_id}/student-and-teacher", openapi_extra={"x-right": "look"})
def get_student_and_teacher(line_id: Id, run_id: Id | None = None) -> StudentAndTeacher:
    """Return how closely the student of a distillation follows its teacher.

    Without `run_id` it is the newest distillation whose student was tested.
    """
    return teachers.read(current(), line_id, run_id)
