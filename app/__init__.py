"""Flask 应用工厂。"""
from __future__ import annotations

import os
import sqlite3

from flask import Flask, jsonify, request

from .db import close_db, connect, init_db
from .timeutil import fmt_duration, fmt_time


def create_app(config: dict | None = None) -> Flask:
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "oral-history-audit-dev-secret"),
        JSON_AS_ASCII=False,
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
    )
    if config:
        app.config.update(config)

    # 启动时确保数据库与表存在（AUDIT_DB 可指向临时库，便于测试）
    conn = connect()
    try:
        init_db(conn)
    finally:
        conn.close()

    app.teardown_appcontext(close_db)

    app.jinja_env.filters["fmt"] = fmt_time
    app.jinja_env.filters["fmt_dur"] = fmt_duration

    from .routes_api import bp as api_bp
    from .routes_booth_api import bp as booth_api_bp
    from .routes_booth_web import bp as booth_web_bp
    from .routes_web import bp as web_bp

    app.register_blueprint(web_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(booth_web_bp)
    app.register_blueprint(booth_api_bp)

    @app.errorhandler(404)
    def not_found(err):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "资源不存在"}), 404
        return ("页面不存在", 404)

    @app.errorhandler(500)
    def server_error(err):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": f"服务器内部错误: {err}"}), 500
        return ("服务器内部错误", 500)

    return app


__all__ = ["create_app"]
