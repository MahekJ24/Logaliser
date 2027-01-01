"""Local, disposable presentation environment."""

import argparse

import uvicorn

from .main import create_app


def create_demo():
    return create_app(demo=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args()
    print(
        f"Open http://127.0.0.1:{args.port}/incidents for the offline demo.", flush=True
    )
    uvicorn.run(
        create_demo(),
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
