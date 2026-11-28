#!/usr/bin/env python3
"""Respond to installed parser controllers after production processing was retired."""
import json
import sys


if __name__ == '__main__':
    print(json.dumps({'ok': False, 'errorCode': 'ingestion_scheduler_retired'}))
    sys.exit(1)
