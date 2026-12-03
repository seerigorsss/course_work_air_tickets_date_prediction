"""
Обобщённый сервис CRUD-операций над справочниками (ТЗ п. 4.1.1.2).

Один класс обслуживает авиакомпании, аэропорты, воздушные суда и тарифы,
что исключает дублирование кода. Нарушения ограничений БД преобразуются
в понятные пользователю сообщения.
"""
from typing import Any, Dict, Generic, List, Optional, Sequence, Tuple, Type, TypeVar

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import Base
from app.errors import ConflictError, NotFoundError, ValidationFailed

M = TypeVar("M", bound=Base)


def pg_error_info(exc: Exception) -> Tuple[str, str]:
    """Возвращает (SQLSTATE, имя ограничения) из исключения драйвера asyncpg."""
    orig = getattr(exc, "orig", exc)
    cause = getattr(orig, "__cause__", None) or orig
    sqlstate = getattr(cause, "sqlstate", None) or getattr(orig, "sqlstate", None) or ""
    constraint = getattr(cause, "constraint_name", None) or ""
    return str(sqlstate), str(constraint)


def integrity_to_app_error(exc: IntegrityError, title: str, deleting: bool = False) -> Exception:
    """Преобразует нарушение целостности БД в исключение приложения."""
    sqlstate, constraint = pg_error_info(exc)
    if sqlstate == "23505":  # unique_violation
        return ConflictError(f"{title}: запись с таким значением уже существует ({constraint})", code="duplicate")
    # 23503 — foreign_key_violation; 23001 — restrict_violation (так PostgreSQL 18+ сообщает
    # о нарушении ON DELETE RESTRICT); 23502 — not_null_violation
    if sqlstate in ("23503", "23001", "23502") and deleting:
        return ConflictError(f"{title}: удаление невозможно — существуют связанные записи", code="has_children")
    if sqlstate in ("23503", "23001"):  # нарушение внешнего ключа
        if deleting:
            return ConflictError(f"{title}: удаление невозможно — существуют связанные записи", code="has_children")
        return ValidationFailed(f"{title}: указана несуществующая связанная запись")
    if sqlstate == "23514":  # check_violation
        return ValidationFailed(f"{title}: значение не удовлетворяет ограничениям ({constraint})")
    return ConflictError(f"{title}: нарушение целостности данных")


class CrudService(Generic[M]):
    """CRUD для одной ORM-модели."""

    def __init__(self, model: Type[M], title: str, search_fields: Sequence[str] = (), order_by: str = ""):
        self.model = model
        self.title = title
        self.search_fields = list(search_fields)
        self.order_by = order_by
        self.pk_name = list(model.__table__.primary_key.columns)[0].key

    async def list(
        self,
        session: AsyncSession,
        q: Optional[str] = None,
        filters: Optional[Dict[str, Any]] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Tuple[int, List[M]]:
        """Список с поиском по подстроке, фильтрами и постраничным выводом."""
        stmt = select(self.model)
        if q and self.search_fields:
            pattern = f"%{q.strip()}%"
            stmt = stmt.where(or_(*[getattr(self.model, f).ilike(pattern) for f in self.search_fields]))
        for key, value in (filters or {}).items():
            if value is not None:
                stmt = stmt.where(getattr(self.model, key) == value)
        total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
        order = getattr(self.model, self.order_by or self.pk_name)
        rows = (await session.scalars(stmt.order_by(order).limit(limit).offset(offset))).all()
        return int(total or 0), list(rows)

    async def get(self, session: AsyncSession, obj_id: int) -> M:
        obj = await session.get(self.model, obj_id)
        if obj is None:
            raise NotFoundError(f"{self.title}: запись не найдена")
        return obj

    async def create(self, session: AsyncSession, data: Dict[str, Any]) -> M:
        obj = self.model(**data)
        session.add(obj)
        await self._commit(session)
        await session.refresh(obj)
        return obj

    async def update(self, session: AsyncSession, obj_id: int, data: Dict[str, Any]) -> M:
        obj = await self.get(session, obj_id)
        for key, value in data.items():
            setattr(obj, key, value)
        await self._commit(session)
        await session.refresh(obj)
        return obj

    async def delete(self, session: AsyncSession, obj_id: int) -> None:
        obj = await self.get(session, obj_id)
        await session.delete(obj)
        await self._commit(session, deleting=True)

    async def _commit(self, session: AsyncSession, deleting: bool = False) -> None:
        try:
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            raise integrity_to_app_error(exc, self.title, deleting)
