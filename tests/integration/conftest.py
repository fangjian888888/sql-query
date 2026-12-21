import pytest
from fastapi.testclient import TestClient
from src.web_main import app


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv('SQL_QUERY_AUTH_DB', str(tmp_path / 'identity.db'))
    monkeypatch.setattr('src.auth_routes.load_config', lambda: {'admin': {'username': 'admin', 'password': '1234'}})
    return TestClient(app, base_url='http://localhost', client=('127.0.0.1', 51000))


@pytest.fixture
def client(local):
    def login(password):
        response = local.post('/auth/login', json={'username': 'admin', 'password': password})
        assert response.status_code == 200
        local.headers['x-csrf-token'] = response.json()['csrf_token']
        return response.json()

    assert login('1234')['must_change_password']
    assert local.get('/admin/skills').status_code == 403
    assert local.post('/auth/password', json={'password': 'new-password-test'}).status_code == 200
    assert local.get('/admin/skills').status_code == 401
    assert not login('new-password-test')['must_change_password']
    return local
