from unittest.mock import MagicMock

import pytest

from src import web_admin, web_main as web
from src.datasource_registry import DatasourceRegistry
from src.sql_policy import SQLPolicyError, enforce_row_limit


def test_session_boundary(client):
    assert client.get('/auth/me').json()['authenticated']
    assert client.post('/ask-multi', json={'question': 'x', 'datasource': 'external'}).status_code == 400
    assert client.post('/auth/logout').status_code == 200
    assert client.post('/ask', json={'question': 'x', 'role': 'admin'}).status_code == 401


def test_config_sources(client, monkeypatch, tmp_path):
    registry = DatasourceRegistry(tmp_path / 'registry.db')
    monkeypatch.setattr(web, '_datasource_registry', registry)
    monkeypatch.setattr(web_admin, '_datasource_registry', registry)
    db = dict(host='db', port=3306, database='practice', user='reader', password='never-echo')
    config = {'database': {**db, 'datasources': {'practice': dict(db)}}}
    monkeypatch.setattr(web, 'load_config', lambda: config)
    monkeypatch.setattr('src.web_deps.load_config', lambda: config)
    monkeypatch.setattr('src.vector_store.get_table_structure_by_table', lambda cfg: {'orders': 'id int'})
    root = '/admin/datasources'
    response = client.get(root)
    assert 'never-echo' not in response.text
    items = response.json()['datasources']
    assert [x['name'] for x in items] == ['practice'] and items[0]['is_default']
    assert items[0]['managed_by'] == 'config'
    item = root + '/practice'
    assert client.get(item + '/tables').json()['tables'][0]['enabled']
    assert client.patch(item, json={'enabled': False}).status_code == 403
    assert client.put(item + '/tables', json={'tables': []}).status_code == 403
    assert client.delete(item).status_code == 403
    assert client.post(item + '/refresh-index').status_code == 403
    config['database']['datasources'] = {}
    assert client.get(root).json()['datasources'][0]['name'] == 'default'


def test_external_lifecycle(client, monkeypatch, tmp_path):
    registry = DatasourceRegistry(tmp_path / 'registry.db')
    monkeypatch.setattr(web, '_datasource_registry', registry)
    monkeypatch.setattr(web_admin, '_datasource_registry', registry)
    monkeypatch.setattr('src.web_deps._datasource_registry', registry)
    monkeypatch.setattr(web, '_audit_store', web.AuditStore(tmp_path / 'audit.db'))
    monkeypatch.setenv('SQL_QUERY_DB_REPORT', 'not-for-output')
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [{'table_name': t, 'column_name': 'id', 'data_type': 'integer'} for t in ['a', 'b']]
    connect = MagicMock(return_value=conn)
    monkeypatch.setattr('src.db.get_connection', connect)
    refresh = MagicMock(return_value={'version': 'v1'})
    monkeypatch.setattr('src.vector_store.refresh_vector_index', refresh)
    root = '/admin/datasources'
    item = root + '/sample'
    cfg = dict(db_type='postgres', host='db', port=5432, user='report', database='db', password_env='SQL_QUERY_DB_REPORT')
    payload = dict(name='sample', config=cfg)
    query = dict(question='记录数', datasource='sample')
    assert client.post(root, json=payload).status_code == 200
    assert 'not-for-output' not in client.get(root).text
    assert client.post('/ask', json=query).status_code == 403
    assert client.patch(item, json={'enabled': True}).status_code == 400
    assert client.put(item + '/tables', json={'tables': ['a']}).json()['index_status'] == 'ready'
    assert refresh.call_args.args[0]['allowed_tables'] == {'a'}
    assert [x['enabled'] for x in client.get(item + '/tables').json()['tables']] == [True, False]
    assert client.patch(item, json={'enabled': True}).status_code == 200
    assert 'sample' in client.get('/datasources').text
    monkeypatch.setattr(web, 'generate_sql_with_knowledge', lambda *a, **kw: 'SELECT id FROM a')
    monkeypatch.setattr(web, 'record_usage', MagicMock())
    monkeypatch.setattr('src.reasoning_trace.record_trace', MagicMock())
    monkeypatch.setitem(cfg, 'host', 'bad')
    connect.side_effect = RuntimeError('not-for-output')
    failed = client.post(root, json=payload)
    assert failed.status_code == 400 and 'not-for-output' not in failed.text
    assert registry.get('sample')['host'] == 'db' and registry.allowed_tables('sample') == {'a'}
    connect.side_effect = None
    monkeypatch.setattr(web, 'execute_with_retry', lambda sql, config, *a, **kw: ([{'id': 1}], enforce_row_limit(sql, config), 0))
    assert client.post('/ask', json=query).json()['results'] == [{'id': 1}]
    assert client.put(item + '/tables', json={'tables': []}).status_code == 200
    assert client.post('/ask', json=query).status_code == 403
    assert client.delete(item).status_code == 200
    assert client.post('/ask', json=query).status_code == 404


@pytest.mark.parametrize('dialect', ['mysql', 'postgres'])
def test_table_scope(dialect):
    cfg = dict(database={'db_type': dialect}, datasource_name='sample', allowed_tables={'a'})
    assert 'LIMIT' in enforce_row_limit('SELECT * FROM a', cfg)
    for sql in ['SELECT * FROM b', 'SELECT * FROM other.a', 'SELECT * FROM a JOIN b ON a.id=b.id']:
        with pytest.raises(SQLPolicyError):
            enforce_row_limit(sql, cfg)
