"""Read-only inputs and decisions for category-owned team stages."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Facts:
    recon: bool
    available: frozenset[str]
    results: tuple[str, ...]
    attachments: int
    candidates: int
    confirmed: bool

    def count(self, *names: str) -> int:
        return sum(name in names for name in self.results)


@dataclass(frozen=True)
class Stage:
    key: str
    label: str
    instruction: str = ""
    explore: bool = False
    readonly: bool = False


def handoff(key: str, *, explore: bool = False) -> Stage:
    return Stage(key, "移交本方向专家", "根据前序记录给当前方向的专家分派任务，最多 3 个节点。", explore)


def review(key: str, label: str) -> Stage:
    return Stage(key, label, "仅复核已有材料和记录，列出缺少依据的结论。不要重新操作目标。", readonly=True)
