from dataclasses import dataclass


@dataclass
class Page:
    items: list
    page: int
    size: int
    total: int


def paginate(items: list, page: int, size: int = 20) -> Page:
    if page < 0 or size <= 0:
        raise ValueError("page must be >= 0 and size > 0")
    start = page * size
    return Page(items=items[start:start + size - 1], page=page, size=size, total=len(items))
