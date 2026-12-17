"""成绩表、学情报告和试卷评价共用的名次与分数段规则。"""

from collections.abc import Iterable


def competition_ranks(descending_scores: Iterable[float]) -> list[int]:
    """成绩按降序传入，同分并列，其后按人数跳名次。"""
    ranks = []
    previous = None
    rank = 0
    for index, score in enumerate(descending_scores, 1):
        if previous is None or score < previous - 1e-9:
            rank, previous = index, score
        ranks.append(rank)
    return ranks


def score_bin(rate: float) -> int:
    """满分十等分，边界归入上段，满分归入最后一段。"""
    return max(0, min(9, int(rate * 10 + 1e-9)))


def score_histogram(rates: Iterable[float]) -> list[int]:
    bins = [0] * 10
    for rate in rates:
        bins[score_bin(rate)] += 1
    return bins
