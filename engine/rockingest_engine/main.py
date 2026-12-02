"""Serve the retained workspace or the explicitly enabled qualification database."""
import argparse
import os
import threading


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    os.umask(0o007)
    from .db import connect, migrate, prepare_read_only_workspace
    from . import source_imports
    if source_imports.enabled():
        with connect() as db:
            source_imports.check_lane(db)
        migrate()
    else:
        prepare_read_only_workspace()
    import uvicorn
    from .api import app
    from .views import warm_overview
    if source_imports.enabled():
        app.state.source_worker = threading.Thread(target=source_imports.serve,name='deterministic-imports',daemon=True)
        app.state.source_worker.start()
    else:
        threading.Thread(target=warm_overview, daemon=True).start()
    uvicorn.run(app, host='0.0.0.0', port=4105, access_log=False)


if __name__ == '__main__':
    main()
