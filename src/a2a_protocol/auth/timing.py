"""Time claim checks against an injected clock. PyJWT only knows the wall clock, so its own
time checks are switched off wherever these are used."""

from __future__ import annotations

from typing import Any

import jwt
from jwt.types import Options


def options_without_time_checks(require: list[str] | None = None) -> Options:
    return {"verify_exp": False, "verify_iat": False, "verify_nbf": False, "require": require or []}


def check_times(claims: dict[str, Any], now: float) -> None:
    exp = claims.get("exp")
    if not isinstance(exp, int | float):
        raise jwt.MissingRequiredClaimError("exp")
    if exp <= now:
        raise jwt.ExpiredSignatureError("token has expired")
    nbf = claims.get("nbf")
    if isinstance(nbf, int | float) and nbf > now:
        raise jwt.ImmatureSignatureError("token is not yet valid")
