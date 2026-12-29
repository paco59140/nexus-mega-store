from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..app import COOKIE, Services, admin, client_ip, is_https, svc, viewer
from ..auth import MAX_AGE

router = APIRouter(tags=["comptes"])


class Login(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)
    code: str = Field(default="", max_length=12)


class Setup(Login):
    setup_code: str = Field(max_length=64)


class NewUser(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)
    role: str = "viewer"


class EditUser(BaseModel):
    role: str | None = None
    disabled: bool | None = None
    password: str | None = Field(default=None, max_length=256)


class Password(BaseModel):
    old: str = Field(max_length=256)
    new: str = Field(max_length=256)


class Code(BaseModel):
    code: str = Field(max_length=12)


class Pw(BaseModel):
    password: str = Field(max_length=256)


def me_json(u: dict) -> dict:
    return {k: u[k] for k in ("id", "username", "role", "csrf")} | {"totp": bool(u["totp"])}


def _open(s: Services, request: Request, response: Response, body: Login) -> dict:
    token, u = s.auth.login(body.username, body.password, body.code, client_ip(request), request.headers.get("user-agent", ""))
    response.set_cookie(COOKIE, token, max_age=MAX_AGE, httponly=True, samesite="strict", secure=s.cfg.cookie_secure or is_https(request), path="/api")
    s.db.audit(u["username"], "connexion", client_ip(request))
    return me_json(u)


@router.get("/auth/state")
def state(request: Request, s: Services = Depends(svc)):
    u = s.auth.session(request.cookies.get(COOKIE))
    return {"setup_required": s.auth.needs_setup(), "user": me_json(u) if u else None}


@router.post("/auth/setup", status_code=201)
def setup(body: Setup, request: Request, response: Response, s: Services = Depends(svc)):
    s.auth.setup(body.setup_code, body.username, body.password, client_ip(request))
    s.db.audit(body.username, "création du premier administrateur", client_ip(request))
    return _open(s, request, response, body)


@router.post("/auth/login")
def login(body: Login, request: Request, response: Response, s: Services = Depends(svc)):
    try:
        return _open(s, request, response, body)
    except Exception as e:
        if getattr(e, "code", "") != "totp_required" or body.code:
            s.db.audit(None, "connexion", client_ip(request), "refusée")
        raise


@router.post("/auth/logout")
def logout(request: Request, response: Response, s: Services = Depends(svc), u: dict = viewer):
    s.auth.logout(request.cookies.get(COOKIE, ""))
    response.delete_cookie(COOKIE, path="/api")
    s.db.audit(u["username"], "déconnexion")
    return {"ok": True}


@router.post("/account/password")
def password(body: Password, s: Services = Depends(svc), u: dict = viewer):
    s.auth.change_password(u["id"], body.old, body.new, u["token_hash"])
    s.db.audit(u["username"], "changement de mot de passe")
    return {"ok": True}


@router.post("/account/totp")
def totp_begin(s: Services = Depends(svc), u: dict = viewer):
    if u["totp"]:
        raise HTTPException(409, "la double authentification est déjà active")
    return s.auth.totp_begin(u["id"])


@router.post("/account/totp/enable")
def totp_enable(body: Code, s: Services = Depends(svc), u: dict = viewer):
    s.auth.totp_enable(u["id"], body.code)
    s.db.audit(u["username"], "double authentification activée")
    return {"ok": True}


@router.post("/account/totp/disable")
def totp_disable(body: Pw, s: Services = Depends(svc), u: dict = viewer):
    s.auth.totp_disable(u["id"], body.password)
    s.db.audit(u["username"], "double authentification désactivée")
    return {"ok": True}


@router.get("/users")
def users(s: Services = Depends(svc), _: dict = admin):
    return s.db.all("SELECT id,username,role,disabled,totp_secret IS NOT NULL totp,created FROM users ORDER BY username")


@router.post("/users", status_code=201)
def add_user(body: NewUser, s: Services = Depends(svc), u: dict = admin):
    r = s.auth.create_user(body.username, body.password, body.role)
    s.db.audit(u["username"], "création d'utilisateur", body.username, detail=body.role)
    return r


@router.patch("/users/{uid}")
def edit_user(uid: int, body: EditUser, s: Services = Depends(svc), u: dict = admin):
    s.auth.update_user(uid, u["id"], body.role, body.disabled, body.password)
    s.db.audit(u["username"], "modification d'utilisateur", str(uid), detail=body.model_dump_json(exclude={"password"}, exclude_none=True))
    return {"ok": True}


@router.delete("/users/{uid}")
def del_user(uid: int, s: Services = Depends(svc), u: dict = admin):
    if uid == u["id"]:
        raise HTTPException(409, "vous ne pouvez pas supprimer votre propre compte")
    s.auth.delete_user(uid)
    s.db.audit(u["username"], "suppression d'utilisateur", str(uid))
    return {"ok": True}
