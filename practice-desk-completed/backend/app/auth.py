import hashlib
import os
import re
from functools import lru_cache

import bcrypt
from fastapi import HTTPException, Request, Response
from itsdangerous import BadData, URLSafeTimedSerializer
from pydantic import BaseModel, Field, field_validator

SESSION_COOKIE = "practice_desk_session"
SESSION_SECONDS = 8 * 60 * 60


class Credentials(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=12, max_length=72)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value):
        value = value.strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+", value, re.ASCII):
            raise ValueError("Enter a valid email address")
        return value

    @field_validator("password")
    @classmethod
    def validate_password(cls, value):
        if len(value.encode()) > 72:
            raise ValueError("Password exceeds the 72-byte limit")
        return value


class Signup(Credentials):
    name: str = Field(min_length=1, max_length=100)
    firm_name: str = Field(min_length=1, max_length=100)


@lru_cache(maxsize=1)
def session_signer():
    secret = os.environ.get("SESSION_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError("Set SESSION_SECRET to a randomly generated value of at least 32 characters.")
    return URLSafeTimedSerializer(secret, salt="practice-desk-session-v1",
                                  signer_kwargs={"digest_method": hashlib.sha256})


def session_user(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        try:
            user_id = session_signer().loads(token, max_age=SESSION_SECONDS)
            if isinstance(user_id, str):
                return user_id
        except BadData:
            pass
    raise HTTPException(401, "Sign in to continue.")


def start_session(response: Response, user_id: str):
    response.set_cookie(SESSION_COOKIE, session_signer().dumps(user_id),
                        max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                        secure=os.getenv("SESSION_COOKIE_SECURE", "true").lower() != "false")


def password_hash(password):
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt())


@lru_cache(maxsize=1)
def dummy_hash():
    return bcrypt.hashpw(os.urandom(32), bcrypt.gensalt())


def verify_password(password, stored):
    matched = bcrypt.checkpw(password.encode(), stored or dummy_hash())
    return bool(stored and matched)
