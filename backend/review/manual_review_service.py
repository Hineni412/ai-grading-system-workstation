from __future__ import annotations

from typing import Any

from backend.repositories.access import GradingRepositoryAccess, as_grading_repositories


class ManualReviewService:
    def __init__(self, db: GradingRepositoryAccess) -> None:
        self.review = as_grading_repositories(db).reviews

    def apply_review_adjustments(
        self,
        session_id: int,
        adjustments: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return self.review.apply_session_review_adjustments(session_id, adjustments)
