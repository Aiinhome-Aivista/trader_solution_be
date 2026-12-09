"""Entry point: `python main.py` starts the API with uvicorn."""
import os

import uvicorn

if __name__ == "__main__":
    reload = os.getenv("APP_ENV", "development") != "production"
    uvicorn.run(
        "app.main:app",
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        reload=reload,
        reload_dirs=["app"] if reload else None,
    )
