"""User accounts."""

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from feedhub.models import User
from feedhub.security import hash_password, needs_rehash, verify_password
from feedhub.services.errors import AuthenticationError, ConflictError, InvalidInputError

MIN_PASSWORD_LENGTH = 8
# Burns the same argon2 time for unknown emails so login timing doesn't reveal accounts.
_DUMMY_HASH = hash_password("feedhub-timing-equalizer")


def normalize_email(email: str) -> str:
    return email.strip().lower()


def validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise InvalidInputError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if password.strip() == "":
        raise InvalidInputError("password must not be blank")


async def get_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(select(User).where(User.email == normalize_email(email)))


async def create_user(
    session: AsyncSession, email: str, password: str, *, is_admin: bool = False
) -> User:
    validate_password(password)
    email = normalize_email(email)
    if await get_by_email(session, email) is not None:
        raise ConflictError("a user with this email already exists")
    user = User(email=email, password_hash=hash_password(password), is_admin=is_admin)
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise ConflictError("a user with this email already exists") from exc
    return user


async def authenticate(session: AsyncSession, email: str, password: str) -> User:
    user = await get_by_email(session, email)
    if user is None:
        verify_password(_DUMMY_HASH, password)
        raise AuthenticationError("invalid email or password")
    if not verify_password(user.password_hash, password) or not user.is_active:
        raise AuthenticationError("invalid email or password")
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    return user


async def change_password(session: AsyncSession, user: User, current: str, new: str) -> None:
    if not verify_password(user.password_hash, current):
        raise AuthenticationError("current password is incorrect")
    validate_password(new)
    user.password_hash = hash_password(new)
    await session.flush()


async def count_users(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(User)) or 0)
