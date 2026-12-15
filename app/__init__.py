from flask import Flask

def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="../static",
        static_url_path="/static",
    )
    app.secret_key = __import__("os").environ.get("SECRET_KEY", "dev")

    from .routes import bp
    app.register_blueprint(bp)

    return app
