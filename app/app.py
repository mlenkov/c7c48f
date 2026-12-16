"""WSGI-точка входа: waitress-serve --port=18773 app:app."""

from webapp import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=18775, debug=True)
