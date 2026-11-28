"""Serve the retained Rockingest workspace without starting workflow executors."""
import argparse
import os
import threading


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    os.umask(0o007)
    from .db import prepare_read_only_workspace
    prepare_read_only_workspace()
    import uvicorn
    from .api import app
    from .views import warm_overview
    threading.Thread(target=warm_overview, daemon=True).start()
    uvicorn.run(app, host='0.0.0.0', port=4105, access_log=False)


if __name__ == '__main__':
    main()
