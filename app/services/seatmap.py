"""
Построение схемы салона воздушного судна.

Схема рассадки (поле ``aircraft.seatmap``) задаёт число кресел в блоках
ряда между проходами: ``3-3`` → ``ABC DEF``, ``2-4-2`` → ``AB CDEF GH``.
Места нумеруются ряд за рядом до достижения общей вместимости
(``aircraft.total_capacity``), последний ряд может быть неполным.
Буква I не используется (как принято в авиации).
"""
from typing import Iterable, List, Optional, Set

from app.schemas.flight import SeatMapOut, SeatOut, SeatRowOut

_LETTERS = "ABCDEFGHJKL"


def layout_blocks(seatmap: str) -> List[int]:
    """Размеры блоков кресел в ряду: ``'2-4-2'`` → ``[2, 4, 2]``."""
    try:
        blocks = [int(x) for x in seatmap.split("-") if x.strip()]
    except ValueError:
        blocks = []
    return [b for b in blocks if b > 0] or [3, 3]


def row_letters(seatmap: str) -> List[str]:
    """Буквы мест в ряду."""
    count = sum(layout_blocks(seatmap))
    return list(_LETTERS[:count])


def all_seats(seatmap: str, capacity: int) -> List[str]:
    """Полный упорядоченный список номеров мест салона."""
    letters = row_letters(seatmap)
    seats: List[str] = []
    row = 1
    while len(seats) < capacity:
        for letter in letters:
            if len(seats) >= capacity:
                break
            seats.append(f"{row}{letter}")
        row += 1
    return seats


def is_valid_seat(seat: str, seatmap: str, capacity: int) -> bool:
    """Существует ли место с таким номером в салоне."""
    return seat.upper() in set(all_seats(seatmap, capacity))


def build_seat_map(flight_id: int, seatmap: str, capacity: int, occupied: Iterable[str]) -> SeatMapOut:
    """Формирует схему салона с отметкой занятых мест (проходы — ``None``)."""
    occupied_set: Set[str] = {s.upper() for s in occupied}
    blocks = layout_blocks(seatmap)
    letters = row_letters(seatmap)
    seats = all_seats(seatmap, capacity)
    by_row = {}
    for seat in seats:
        row_no = int(seat[:-1])
        by_row.setdefault(row_no, set()).add(seat[-1])

    rows: List[SeatRowOut] = []
    for row_no in sorted(by_row):
        cells: List[Optional[SeatOut]] = []
        idx = 0
        for b, size in enumerate(blocks):
            if b > 0:
                cells.append(None)  # проход
            for letter in letters[idx: idx + size]:
                number = f"{row_no}{letter}"
                if letter in by_row[row_no]:
                    cells.append(SeatOut(number=number, occupied=number in occupied_set))
                else:
                    cells.append(None)
            idx += size
        rows.append(SeatRowOut(row=row_no, seats=cells))

    occupied_count = len(occupied_set & set(seats))
    return SeatMapOut(
        flight_id=flight_id,
        layout=seatmap,
        letters=letters,
        total=capacity,
        occupied_count=occupied_count,
        available=capacity - occupied_count,
        rows=rows,
    )
