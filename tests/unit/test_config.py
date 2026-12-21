from src.config import get_datasource


def test_datasource_inherits_db_type_and_timeout_policy():
    config = {"database": {
        "db_type": "postgres", "connect_timeout": 8,
        "datasources": {"tenant": {"host": "db", "database": "tenant", "user": "u", "password": "p"}},
    }}
    datasource = get_datasource(config, "tenant")
    assert datasource["db_type"] == "postgres"
    assert datasource["connect_timeout"] == 8


def test_datasource_can_override_inherited_defaults():
    config = {"database": {
        "db_type": "mysql", "connect_timeout": 5,
        "datasources": {"tenant": {"db_type": "postgres", "connect_timeout": 9}},
    }}
    datasource = get_datasource(config, "tenant")
    assert datasource["db_type"] == "postgres"
    assert datasource["connect_timeout"] == 9
