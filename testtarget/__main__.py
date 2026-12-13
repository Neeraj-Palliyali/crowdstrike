"""Run the test target: python -m testtarget (env: CONTROL_PORT=9000, OPEN_PORTS=22,80,443,6379)."""

import os

import uvicorn

from testtarget.app import app_from_env

if __name__ == "__main__":
    uvicorn.run(app_from_env(), host="0.0.0.0", port=int(os.environ.get("CONTROL_PORT", "9000")))
