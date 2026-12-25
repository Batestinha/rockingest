"""Serve the private reader only on its dedicated local Unix socket."""
import os
from pathlib import Path
import socket
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer
from intake import Intake
from unified_review import application, SCHEMA


class LocalServer(WSGIServer):
    address_family = socket.AF_UNIX

    def server_bind(self):
        self.socket.bind(self.server_address)
        self.server_name = 'rockingest-reader'
        self.server_port = 0
        self.setup_environ()

    def get_request(self):
        connection, _ = self.socket.accept()
        connection.settimeout(8)
        return connection, ('localhost', 0)


class PrivateHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def serve(state, channel):
    os.umask(0o077)
    db = state / 'state.sqlite'
    if not db.is_file() or db.is_symlink():
        raise ValueError('Missing private snapshot')
    # Keep IP networking disabled. Only the dedicated owner socket can accept a grant.
    seal = os.environ.get("READER_INTAKE_SHA256")
    intake = Intake.load(db, state / "intake.sqlite", seal, SCHEMA) if seal is not None else None
    if os.environ.get("READER_BOOKS") == "1":
        from books import Books
        if intake is None:
            raise ValueError("Missing sealed predecessor")
        intake.books = Books(state / "books.sqlite", Path("/books"),
                             reviews=Path("/reviews") if os.getenv("READER_REVIEWS") == "1"
                             else None).initialize(SCHEMA)
    publisher = None
    if os.getenv("READER_MANUAL_PUBLISH") == "1":
        from manual import Manual
        publisher = Manual()
    app = application(db, (channel / 'token').read_text().strip(), publisher=publisher, intake=intake)
    path = channel / 'review.sock'
    if path.is_socket():
        path.unlink()
    with LocalServer(str(path), PrivateHandler) as server:
        server.set_app(app)
        path.chmod(0o660)
        server.serve_forever()


if __name__ == '__main__':
    serve(Path('/state'), Path('/channel'))
