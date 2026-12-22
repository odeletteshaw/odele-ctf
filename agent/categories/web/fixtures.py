"""Lifecycle of the HTTP servers used by Web benchmarks."""

def start_fixture(module, flag):
    return module.start(flag)


def close_fixture(fixture):
    server, _ = fixture
    try:
        server.shutdown()
    finally:
        server.server_close()
