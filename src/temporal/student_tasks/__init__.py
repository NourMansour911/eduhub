from typing import Any, Dict

from temporal import lazy_getattr

_EXPORTS: Dict[str, str] = {
    "StudentWorkflowActivities": ".activities",
    "CourseQuizWorkflowInput": ".schemas",
    "LectureRefDTO": ".schemas",
    "StudentHistorySnapshotDTO": ".schemas",
    "StudyPlanWorkflowInput": ".schemas",
    "SyllabusSnapshotDTO": ".schemas",
    "WeaknessRemediationWorkflowInput": ".schemas",
    "WorkflowArtifactOutputDTO": ".schemas",
    "WorkflowProgressDTO": ".schemas",
    "CourseQuizWorkflow": ".workflow",
    "CourseStudyPlanWorkflow": ".workflow",
    "WeaknessRemediationWorkflow": ".workflow",
}

__all__ = list(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    return lazy_getattr(__name__, _EXPORTS, name)
