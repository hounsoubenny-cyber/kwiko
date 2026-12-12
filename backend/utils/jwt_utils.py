#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Tue May 19 20:13:28 2026

@author: hounsousamuel
"""

import os, sys
sys.path.insert(1, os.path.dirname(os.path.abspath(os.path.join(__file__, "..", ".."))))
import time
from jose import jwt
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException, status

def create_token(
    data: dict, key: bytes | str, exp: int, not_before: int,
    algorithm: str = None, auth_time: int | float | None = None
):
    """Crée un JWT. `exp` est en MINUTES.

    `auth_time` = instant du VRAI login (mot de passe saisi). À la connexion on ne le donne pas
    (= maintenant) ; au refresh on recopie celui de l'ancien token : c'est ce qui plafonne la durée
    totale d'une session, même avec une chaîne de refresh.
    Lève une erreur si le token n'a pas pu être créé (avant : renvoyait None -> "access_token": null).
    """
    iat = datetime.now(tz=timezone.utc)
    jwt_data = {
        "sub": data["username"],
        "iat": iat,
        "exp": iat + timedelta(minutes=exp),
        "nbf": iat + timedelta(seconds=not_before),
        "auth_time": int(auth_time if auth_time is not None else time.time()),
    }
    try:
        return jwt.encode(jwt_data, key=key, algorithm=algorithm or jwt.ALGORITHMS.HS256)
    except Exception as e:
        raise RuntimeError(f"Création du token impossible : {e}") from e

def verify_token(token:str, key:bytes|str, verify_exp:bool = True, algorithm: str = None):
    try:
        decoded = jwt.decode(
            token, key, 
            algorithms=[algorithm or jwt.ALGORITHMS.HS256], 
            options={
            'verify_exp': verify_exp,
            }
        )
        return decoded["sub"]
    
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="TOKEN_EXPIRED",
            headers={"WWW-Authenticate": "Bearer"}
        )
        
    except jwt.JWTError as e:
        print('Erreur jwt: ', type(e).__name__, ": ", str(e))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token invlide",
            headers={"WWW-Authenticate": "Bearer"}
        )
    
    except Exception as e:
        print('Erreur : ', type(e).__name__, ": ", str(e))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Erreur générale !",
            headers={"WWW-Authenticate": "Bearer"}
            )
        
def verify_token_for_refresh(
    token: str, key: bytes | str, grace_seconds: float, max_session_seconds: float,
    algorithm: str = None,
) -> dict:
    """Pour le REFRESH. Renvoie les claims si :
      - la signature est valide (toujours vérifiée) ;
      - le token est valide, ou expiré depuis au plus `grace_seconds` (sinon 401 TOKEN_EXPIRED) ;
      - la session (depuis le vrai login, claim `auth_time`) a moins de `max_session_seconds`
        (sinon 401 SESSION_TOO_OLD).
    """
    def _unauthorized(detail: str) -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=detail,
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        claims = jwt.decode(
            token, key, algorithms=[algorithm or jwt.ALGORITHMS.HS256],
            options={"verify_exp": False},
        )
        claims["sub"]
        exp = float(claims["exp"])
    except (jwt.JWTError, KeyError, TypeError, ValueError):
        raise _unauthorized("Token invalide")

    now = time.time()
    if now > exp + grace_seconds:
        raise _unauthorized("TOKEN_EXPIRED")
    started = float(claims.get("auth_time", claims.get("iat", 0)))
    if now - started > max_session_seconds:
        raise _unauthorized("SESSION_TOO_OLD")
    return claims


if __name__ == "__main__":
    token = jwt.encode({'a': 'b'}, 'secret'.encode(), algorithm='HS256')
    print(token)
    data = jwt.decode(token, "secret")
    print(data)