"""Dedicated judge rehearsal server. --stall-once delays the first reconciliation for 40 seconds."""

import argparse
import threading
import time

from itc_guard.server import HOST, MCP_PATH, PORT, create_server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stall-once", action="store_true")
    args = parser.parse_args()
    server, store = create_server()
    if args.stall_once:
        original = store.run_engine_for_dataset
        lock = threading.Lock()
        pending = True

        def delayed(*args, **kwargs):
            nonlocal pending
            with lock:
                stall = pending
                pending = False
            if stall:
                print("QA stall: pausing one reconciliation for 40 seconds", flush=True)
                time.sleep(40)
            return original(*args, **kwargs)

        store.run_engine_for_dataset = delayed
    # mcp/server/mcpserver/server.py (2.3.0); same transport arguments as itc_guard.server.main.
    server.run("streamable-http", host=HOST, port=PORT, streamable_http_path=MCP_PATH)


if __name__ == "__main__":
    main()
