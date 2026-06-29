# app/auth.py
import os
import hashlib
from fastapi import Request, HTTPException, status

WEB_PASSWORD = os.getenv("WEB_PASSWORD", "watcher123").strip("'\"")
PASSWORD_HASH = hashlib.sha256(WEB_PASSWORD.encode()).hexdigest()

def is_authenticated(request: Request) -> bool:
    token = request.cookies.get("session_token")
    return token == PASSWORD_HASH

def verify_api_auth(request: Request):
    if not is_authenticated(request):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated"
        )
