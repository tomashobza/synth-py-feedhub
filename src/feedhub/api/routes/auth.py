from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm

from feedhub.api.deps import CurrentUser, SessionDep, SettingsDep
from feedhub.api.schemas import PasswordChange, RegisterRequest, TokenResponse, UserOut
from feedhub.security import create_access_token
from feedhub.services import users

router = APIRouter(tags=["auth"])


@router.post("/auth/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, session: SessionDep, settings: SettingsDep) -> UserOut:
    if not settings.allow_registration:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "registration is disabled")
    user = await users.create_user(session, body.email, body.password)
    await session.commit()
    return UserOut.model_validate(user)


@router.post("/auth/token", response_model=TokenResponse)
async def token(
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    session: SessionDep,
    settings: SettingsDep,
) -> TokenResponse:
    user = await users.authenticate(session, form.username, form.password)
    await session.commit()
    return TokenResponse(
        access_token=create_access_token(user.id, settings),
        expires_in=settings.access_token_ttl_seconds,
    )


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser) -> UserOut:
    return UserOut.model_validate(user)


@router.post("/me/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(body: PasswordChange, user: CurrentUser, session: SessionDep) -> None:
    await users.change_password(session, user, body.current_password, body.new_password)
    await session.commit()
