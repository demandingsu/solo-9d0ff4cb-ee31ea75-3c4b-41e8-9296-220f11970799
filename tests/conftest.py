import os

import pytest


@pytest.fixture()
def app(tmp_path):
    # 每个测试使用独立 SQLite 文件，避免污染
    os.environ["AUDIT_DB"] = str(tmp_path / "test_audit.db")
    from app import create_app

    application = create_app()
    application.config["TESTING"] = True
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()
