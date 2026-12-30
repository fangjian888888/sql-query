"""Multi-user Web boundary. Anonymous requests can only access public shells and login."""
import os
from fastapi import APIRouter, Request, HTTPException, Depends
from fastapi.responses import JSONResponse
from src import admin_auth
from src.config import load_config

router = APIRouter()


def session(request):
    return admin_auth.current_session(request.cookies.get('sql_query_session'), load_config().get('admin', {}))


def admin_claims(request: Request) -> dict:
    if hasattr(request.state, 'admin'):
        return request.state.admin
    claims = session(request)
    if not claims:
        raise HTTPException(401, '请先登录')
    if claims['must_change_password'] and request.url.path.rstrip('/') not in {'/auth/logout', '/auth/password'}:
        raise HTTPException(403, '请先修改初始密码')
    if request.method not in {'GET', 'HEAD', 'OPTIONS'} and not admin_auth.validate_csrf(
        claims, request.headers.get('x-csrf-token'), request.cookies.get('sql_query_csrf')
    ):
        raise HTTPException(403, 'CSRF validation failed')
    return claims


@router.post('/auth/login')
def login(payload: dict, request: Request):
    config = load_config().get('admin', {})
    local = bool(request.client and request.client.host in {'127.0.0.1', '::1'}
                 and request.url.hostname in {'localhost', '127.0.0.1', '::1'}
                 and not any(h in request.headers for h in ('forwarded', 'x-forwarded-for', 'x-forwarded-host')))
    if request.headers.get('origin') not in (None, str(request.base_url).rstrip('/')):
        raise HTTPException(403, '请从本站登录')
    username = str(payload.get('username', ''))
    try:
        token, csrf, must_change = admin_auth.login(config, username, str(payload.get('password', '')), local)
    except admin_auth.AuthUnavailableError as exc:
        # 存储故障 ≠ 凭证错误：401 会误导为密码错，503 才能触发运维告警
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(401, str(exc)) from exc
    result = JSONResponse(dict(username=username, csrf_token=csrf, must_change_password=must_change, status='ok'))
    for name, value in (('sql_query_session', token), ('sql_query_csrf', csrf)):
        result.set_cookie(name, value, httponly=name == 'sql_query_session', samesite='strict',
                          secure=os.environ.get('SQL_QUERY_COOKIE_SECURE') == '1' or request.url.scheme == 'https',
                          max_age=int(config.get('session_ttl_seconds', 3600)))
    return result


@router.post('/auth/logout')
def logout(request: Request):
    admin_auth.logout(request.cookies.get('sql_query_session'))
    result = JSONResponse({'status': 'ok'})
    result.delete_cookie('sql_query_session')
    result.delete_cookie('sql_query_csrf')
    return result


@router.post('/auth/password')
def password(request: Request, payload: dict):
    try:
        admin_auth.change_password(request.state.admin, payload.get('password', ''))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return logout(request)


@router.get('/auth/me')
def me(request: Request):
    claims = session(request) or {}
    return dict(authenticated=bool(claims), username=claims.get('sub'), user_id=claims.get('user_id'),
                role=claims.get('role'), csrf_token=claims.get('csrf'),
                must_change_password=bool(claims.get('must_change_password')))


def _require_admin(claims: dict = Depends(admin_claims)) -> dict:
    if claims.get('role') != 'admin':
        raise HTTPException(403, '仅管理员可操作')
    return claims


@router.get('/admin/users')
def list_users(claims: dict = Depends(_require_admin)):
    return admin_auth.list_users()


@router.post('/admin/users')
def create_user(payload: dict, claims: dict = Depends(_require_admin)):
    try:
        return admin_auth.create_user(str(payload.get('username', '')),
                                      str(payload.get('password', '')),
                                      str(payload.get('role', 'business')))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.patch('/admin/users/{user_id}')
def update_user(user_id: int, payload: dict, claims: dict = Depends(_require_admin)):
    try:
        result = None
        # 两个字段都传时都执行（旧逻辑 status 分支直接 return，role 被静默丢弃）
        if 'role' in payload:
            result = admin_auth.set_user_role(user_id, str(payload['role']))
        if 'status' in payload:
            result = admin_auth.set_user_status(user_id, str(payload['status']))
        if result is not None:
            return result
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    raise HTTPException(400, '需要 status 或 role 字段')


@router.post('/admin/users/{user_id}/reset-password')
def reset_user_password(user_id: int, payload: dict, claims: dict = Depends(_require_admin)):
    try:
        return admin_auth.reset_user_password(user_id, str(payload.get('password', '')))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post('/admin/users/{user_id}/unlock')
def unlock_user(user_id: int, claims: dict = Depends(_require_admin)):
    try:
        return admin_auth.unlock_user(user_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete('/admin/users/{user_id}')
def delete_user(user_id: int, claims: dict = Depends(_require_admin)):
    if claims.get('user_id') == user_id:
        raise HTTPException(403, '不能删除当前登录的账号')
    target = admin_auth.get_user(user_id)
    if target is None:
        raise HTTPException(404, '用户不存在')
    if target.get('role') == 'admin' and target.get('status') == 'active':
        admins = [u for u in admin_auth.list_users() if u.get('role') == 'admin' and u.get('status') == 'active']
        if len(admins) <= 1:
            raise HTTPException(403, '不能删除最后一个管理员')
    admin_auth.delete_user(user_id)
    return {'status': 'ok'}


@router.get('/admin/users/{user_id}/scopes')
def get_user_scopes(user_id: int, claims: dict = Depends(_require_admin)):
    from src.user_scopes import get_user_scopes as _get
    return _get(user_id)


@router.put('/admin/users/{user_id}/scopes')
def set_user_scopes(user_id: int, payload: dict, claims: dict = Depends(_require_admin)):
    from src.user_scopes import set_user_scopes as _set
    try:
        return _set(user_id, payload.get('scopes', []))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
