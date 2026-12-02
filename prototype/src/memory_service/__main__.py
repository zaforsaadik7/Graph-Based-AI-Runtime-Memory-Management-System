"""Local development entry point."""

import uvicorn


def main() -> None:
    """Run the local API bound to loopback only."""
    uvicorn.run("memory_service.api.app:app", host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
