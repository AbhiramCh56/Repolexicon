import logging
import secrets
import time
from urllib.parse import quote, urlencode

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, status, Response, Cookie
from fastapi.responses import RedirectResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.models.user import User
from app.schemas.user import UserCreate, UserResponse, TokenResponse
from app.core.security import get_password_hash, verify_password, create_access_token, create_refresh_token, decode_token, encrypt_token
from app.core.config import settings
from app.core import rate_limit
from app.api.deps import get_current_user, get_optional_user

logger = logging.getLogger(__name__)

router = APIRouter()

# Auth rate-limit budgets. Numeric values live in config so production can tune
# them without a code change; the scopes keep the counters in separate buckets.
_REGISTER_IP = rate_limit.Limit(
    "register-ip", settings.REGISTER_IP_LIMIT, settings.REGISTER_IP_WINDOW_SECONDS
)
_LOGIN_IP = rate_limit.Limit(
    "login-ip", settings.LOGIN_IP_LIMIT, settings.LOGIN_IP_WINDOW_SECONDS
)
_LOGIN_ACCOUNT = rate_limit.Limit(
    "login-account",
    settings.LOGIN_ACCOUNT_LIMIT,
    settings.LOGIN_ACCOUNT_WINDOW_SECONDS,
)
_REFRESH_IP = rate_limit.Limit(
    "refresh-ip", settings.REFRESH_IP_LIMIT, settings.REFRESH_IP_WINDOW_SECONDS
)
_OAUTH_IP = rate_limit.Limit(
    "oauth-ip", settings.OAUTH_IP_LIMIT, settings.OAUTH_IP_WINDOW_SECONDS
)

# Instantiated once so every route shares the same in-process store.
_register_ip_guard = rate_limit.limit_by_ip(_REGISTER_IP)
_login_ip_guard = rate_limit.limit_by_ip(_LOGIN_IP)
_login_account_guard = rate_limit.limit_by_account(_LOGIN_ACCOUNT)
_refresh_ip_guard = rate_limit.limit_by_ip(_REFRESH_IP)
_oauth_ip_guard = rate_limit.limit_by_ip(_OAUTH_IP)

# Single-use in-process OAuth state: state -> (expires_at, link_user_id, private_repos).
# Like the rate limiter, this assumes a single worker (see deploy/azure/repomind.service).
_OAUTH_STATES: dict[str, tuple[float, str | None, bool]] = {}


def _oauth_credentials(provider: str) -> tuple[str | None, str | None]:
    if provider == "google":
        return settings.GOOGLE_CLIENT_ID, settings.GOOGLE_CLIENT_SECRET
    if provider == "github":
        return settings.GITHUB_CLIENT_ID, settings.GITHUB_CLIENT_SECRET
    return None, None


def configured_oauth_providers() -> list[str]:
    return [p for p in ("google", "github") if all(_oauth_credentials(p))]


def _set_refresh_cookie(response: Response, user_id) -> None:
    response.set_cookie(
        key="refresh_token",
        value=create_refresh_token(subject=user_id),
        httponly=True,
        secure=settings.ENVIRONMENT == "production",
        samesite="lax",
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60,
    )


def _oauth_error_redirect(message: str) -> RedirectResponse:
    resp = RedirectResponse(
        url=f"{settings.FRONTEND_URL.rstrip('/')}/?auth=login&oauth_error={quote(message)}",
        status_code=status.HTTP_302_FOUND,
    )
    resp.delete_cookie("oauth_state", path="/")
    return resp


def _fetch_oauth_identity(provider: str, code: str) -> tuple[str, str, bool, str | None, bool]:
    """Exchange an OAuth code -> (provider_user_id, email, email_verified, token, private_granted)."""
    client_id, client_secret = _oauth_credentials(provider)
    redirect_uri = f"{settings.BACKEND_PUBLIC_URL.rstrip('/')}/api/v1/auth/{provider}/callback"

    with httpx.Client(timeout=15.0) as client:
        if provider == "google":
            tok = client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            tok.raise_for_status()
            access = tok.json()["access_token"]
            res = client.get(
                "https://openidconnect.googleapis.com/v2/userinfo",
                headers={"Authorization": f"Bearer {access}"},
            )
            res.raise_for_status()
            info = res.json()
            # Google token is used only to read profile; never stored.
            return str(info["sub"]), info["email"].lower(), bool(info.get("email_verified")), None, False

        tok = client.post(
            "https://github.com/login/oauth/access_token",
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
            },
            headers={"Accept": "application/json"},
        )
        tok.raise_for_status()
        body = tok.json()
        access = body["access_token"]  # raises KeyError (caught by caller) on error responses
        headers = {"Authorization": f"Bearer {access}", "Accept": "application/vnd.github+json"}
        u = client.get("https://api.github.com/user", headers=headers)
        u.raise_for_status()
        e = client.get("https://api.github.com/user/emails", headers=headers)
        e.raise_for_status()
        emails = e.json()
        chosen = next(
            (x for x in emails if x.get("primary") and x.get("verified")),
            next((x for x in emails if x.get("verified")), None),
        )
        if not chosen:
            return str(u.json()["id"]), "", False, access, False
        return (
            str(u.json()["id"]),
            chosen["email"].lower(),
            True,
            access,
            "repo" in body.get("scope", ""),
        )


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def register(
    user_in: UserCreate,
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(_register_ip_guard),
):
    """Register a new user."""
    user = db.query(User).filter(User.email == user_in.email).first()
    if user:
        raise HTTPException(status_code=400, detail="Email already registered")
    
    hashed_password = get_password_hash(user_in.password)
    db_user = User(email=user_in.email, hashed_password=hashed_password)
    
    db.add(db_user)
    db.commit()
    db.refresh(db_user)
    return db_user

@router.post("/login", response_model=TokenResponse)
def login(
    response: Response, 
    form_data: OAuth2PasswordRequestForm = Depends(), 
    db: Session = Depends(get_db),
    _rate_limit_ip: None = Depends(_login_ip_guard),
    _rate_limit_account: None = Depends(_login_account_guard),
):
    """Authenticate user, return access token, and set HttpOnly refresh cookie."""
    user = db.query(User).filter(User.email == form_data.username).first()
    if not user or not user.hashed_password or not verify_password(form_data.password, user.hashed_password):
        detail = (
            "This account uses Google/GitHub sign-in"
            if user and not user.hashed_password
            else "Incorrect email or password"
        )
        raise HTTPException(status_code=400, detail=detail)

    access_token = create_access_token(subject=user.id)
    _set_refresh_cookie(response, user.id)

    return {"access_token": access_token, "token_type": "bearer"}

@router.post("/refresh", response_model=TokenResponse)
def refresh_token(
    refresh_token: str = Cookie(None),
    _rate_limit: None = Depends(_refresh_ip_guard),
):
    """Generate a new access token using the HttpOnly refresh token cookie."""
    if not refresh_token:
        raise HTTPException(status_code=401, detail="Refresh token missing")
        
    try:
        payload = decode_token(refresh_token)
        user_id = payload.get("sub")
        token_type = payload.get("type")
        
        if user_id is None or token_type != "refresh":
            raise HTTPException(status_code=401, detail="Invalid refresh token")
            
        new_access_token = create_access_token(subject=user_id)
        return {"access_token": new_access_token, "token_type": "bearer"}
        
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

@router.post("/logout")
def logout(response: Response):
    """Clear the refresh token cookie."""
    response.delete_cookie(key="refresh_token", httponly=True, secure=settings.ENVIRONMENT == "production", samesite="lax")
    return {"message": "Successfully logged out"}

@router.get("/{provider}/start")
def start_oauth(
    provider: str,
    response: Response,
    private_repos: bool = False,
    current_user: User | None = Depends(get_optional_user),
    _rate_limit: None = Depends(_oauth_ip_guard),
):
    """Start OAuth sign-in (or GitHub private-repo connect for a logged-in user)."""
    if provider not in ("google", "github"):
        raise HTTPException(status_code=404, detail="Unknown provider")
    client_id, client_secret = _oauth_credentials(provider)
    if not client_id or not client_secret:
        raise HTTPException(status_code=503, detail=f"{provider.title()} sign-in is not configured")

    now = time.time()
    for key in [k for k, v in _OAUTH_STATES.items() if v[0] <= now]:
        _OAUTH_STATES.pop(key, None)
    if len(_OAUTH_STATES) >= 10_000:
        raise HTTPException(status_code=503, detail="Too many pending sign-in attempts. Try again shortly.")

    state = secrets.token_urlsafe(32)
    private = private_repos and provider == "github"
    # Link to the logged-in account only for explicit GitHub private-repo connects.
    link_user_id = str(current_user.id) if (current_user and private) else None
    _OAUTH_STATES[state] = (now + 600, link_user_id, private)

    scope = ("openid email profile" if provider == "google"
             else "read:user user:email repo" if private else "read:user user:email")
    base_url = ("https://accounts.google.com/o/oauth2/v2/auth" if provider == "google"
                else "https://github.com/login/oauth/authorize")
    params = {
        "client_id": client_id,
        "redirect_uri": f"{settings.BACKEND_PUBLIC_URL.rstrip('/')}/api/v1/auth/{provider}/callback",
        "response_type": "code",
        "scope": scope,
        "state": state,
    }
    response.set_cookie(
        key="oauth_state",
        value=state,
        httponly=True,
        secure=settings.ENVIRONMENT == "production",
        samesite="lax",
        max_age=600,
        path="/",
    )
    return {"authorization_url": f"{base_url}?{urlencode(params)}"}


@router.get("/{provider}/callback")
def oauth_callback(
    provider: str,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    oauth_state: str | None = Cookie(None),
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(_oauth_ip_guard),
):
    """Finish OAuth, link/create user, set refresh cookie and return to frontend."""
    if provider not in ("google", "github"):
        return _oauth_error_redirect("Unknown sign-in provider.")
    entry = _OAUTH_STATES.pop(state, None) if state else None
    if error:
        return _oauth_error_redirect("Sign-in was cancelled.")
    if not code or not state or oauth_state != state or not entry or entry[0] < time.time():
        return _oauth_error_redirect("Sign-in session expired. Please try again.")

    _, link_user_id, private_repos = entry
    try:
        uid, email, verified, token, private_granted = _fetch_oauth_identity(provider, code)
    except Exception:
        logger.warning("OAuth code exchange failed for provider %s", provider, exc_info=True)
        return _oauth_error_redirect(f"{provider.title()} sign-in failed. Please try again.")

    if not email or not verified:
        return _oauth_error_redirect("Your account has no verified email address.")

    try:
        if link_user_id and provider == "github":
            user = db.query(User).filter(User.id == link_user_id).first()
            other = db.query(User).filter(User.github_id == uid).first()
            if not user:
                return _oauth_error_redirect("Please sign in and connect GitHub again.")
            if other and str(other.id) != str(user.id):
                return _oauth_error_redirect("This GitHub account is already linked to another user.")
            user.github_id = uid
        else:
            col = User.google_sub if provider == "google" else User.github_id
            user = db.query(User).filter(col == uid).first()
            if not user:
                user = db.query(User).filter(func.lower(User.email) == email.lower()).first()
                if user:
                    if provider == "google":
                        user.google_sub = uid
                    else:
                        user.github_id = uid
            if not user:
                user = User(
                    email=email,
                    hashed_password=None,
                    google_sub=uid if provider == "google" else None,
                    github_id=uid if provider == "github" else None,
                )
                db.add(user)

        if provider == "github" and private_repos and private_granted and token:
            user.github_token_encrypted = encrypt_token(token)
            user.github_private_access = True

        db.commit()
    except IntegrityError:
        db.rollback()
        return _oauth_error_redirect("Account could not be linked. Please try again.")
    except Exception:
        db.rollback()
        logger.exception("OAuth account persistence failed for provider %s", provider)
        return _oauth_error_redirect(f"{provider.title()} sign-in failed. Please try again.")

    if not user.is_active:
        return _oauth_error_redirect("This account is inactive.")

    # Frontend exchanges the HttpOnly refresh cookie via existing /auth/refresh.
    dest = f"{settings.FRONTEND_URL.rstrip('/')}/?oauth=success"
    if link_user_id:
        dest += "&connected=github"
    resp = RedirectResponse(url=dest, status_code=status.HTTP_302_FOUND)
    _set_refresh_cookie(resp, user.id)
    resp.delete_cookie("oauth_state", path="/")
    return resp


@router.get("/me", response_model=UserResponse)
def get_current_user_profile(current_user: User = Depends(get_current_user)):
    """Fetch the currently logged in user's profile."""
    return current_user