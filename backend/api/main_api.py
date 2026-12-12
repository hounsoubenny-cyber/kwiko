#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Mon Jul 20 20:13:45 2026

@author: hounsousamuel
"""

import os
import sys
import uvicorn
import atexit
import threading
sys.path.insert(1, os.path.dirname(os.path.abspath(os.path.join(__file__, "..", "..", ".."))))

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from slowapi.errors import RateLimitExceeded

from kwiko.backend.core.db_manager import DBManager
from kwiko.backend.core.rag_engine import RAGEngine
from kwiko.backend.core.llm_manager import LLMManager
from kwiko.backend.api.router import router, get_db, get_llm, get_rag
from kwiko.backend.config import DB_URL, EMBEDDING_MODEL
from kwiko.backend.utils.signal_manager import signal_manager
from kwiko.backend.utils.limiter import get_remote_address, limiter
from kwiko.backend.utils.safe_path import safe_file
from kwiko.backend.config import (
    LIMITE,
    REACT_EXISTS,
    ALLOWED_ORIGINS,
    BUILD_DIR,
    STATIC_DIR,
    INDEX_HTML,
    ASSETS_DIR,
    FORWARDED_ALLOW_IPS,
    WHATSAPP_APP_SECRET,
)


server = None

def get_loop():
    return "asyncio" if sys.platform == "win32" else "uvloop"

@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        app.state.db_manager = get_db()
        app.state.rag_engine = get_rag()
        app.state.llm_manager = get_llm()
    
        print("✅ Kwiko backend démarré")
        if not WHATSAPP_APP_SECRET:
            print("⚠️  KWIKO_WHATSAPP_APP_SECRET absent : les webhooks WhatsApp ne sont PAS vérifiés (signature Meta).")
    
        def _on_shutdown_signal(sig, frame):
            print(f"\n🛑 Signal {sig} reçu, arrêt de Kwiko...")
    
        if threading.current_thread() is threading.main_thread():
            signal_manager(_on_shutdown_signal)
    
    except:
        os._exit(1)

    yield

    print("👋 Kwiko backend arrêté proprement")

app = FastAPI(title="Kwiko API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router, prefix="/api")
app.state.limiter = limiter
if REACT_EXISTS:
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.mount("/build", StaticFiles(directory=BUILD_DIR), name="build")
    app.mount("/assets", StaticFiles(directory=ASSETS_DIR), name="assets")
    

@app.exception_handler(RateLimitExceeded)
async def rate_limit_handler(request: Request, exc: RateLimitExceeded):
    return JSONResponse(
        status_code=429,
        content={
            "error": "Trop rapide !",
            "message": f"{LIMITE} requêtes max par minute",
            "retry_after": 60
        }
    )

@app.get("/health")
async def health():
    return {"status": "ok"}

@app.get("/api/rate-limit-status")
@limiter.limit(f"{LIMITE}/minute")
async def rate_limit_status(request: Request):
    return {
        "ip": get_remote_address(request),
        "limit": f"{LIMITE}/minute"
    }

@app.get("/")
async def home():
    """Sert l'application React - point d'entrée"""
    if REACT_EXISTS:
        return FileResponse(INDEX_HTML)
    else:
        return {
        }
    
    
@app.get("/{full_path:path}")
async def catch_all(full_path: str):
    """Fichiers du build React (config.json, favicon...) puis, pour React Router, index.html.

    Tout accès disque passe par safe_file() : un chemin qui sort de BUILD_DIR ("..", chemin absolu,
    lien symbolique sortant) ou qui n'est pas un fichier est refusé.
    """
    excluded_prefixes = ["api/", "docs", "redoc", "openapi.json"]
    if any(full_path.startswith(prefix) for prefix in excluded_prefixes):
        raise HTTPException(404, detail="Route non trouvée")

    if ".." in full_path.split("/") or "\x00" in full_path or os.path.isabs(full_path):
        raise HTTPException(status_code=404, detail="Introuvable")

    if not REACT_EXISTS:
        raise HTTPException(404, detail="Route non trouvée")

    if full_path:
        file_path = safe_file(BUILD_DIR, full_path)
        if file_path is not None:
            return FileResponse(file_path)
        if os.path.splitext(full_path)[1]:  # un fichier (.js, .json, .png) absent : vrai 404
            raise HTTPException(status_code=404, detail="Introuvable")
    return FileResponse(INDEX_HTML, headers={"Cache-Control": "no-cache"})


def start(app, host: str = "0.0.0.0", port: int = 8000):
    """Démarre le serveur dans un thread séparé.

    workers=1 : un seul process (le modèle d'embedding n'est chargé qu'une fois). On pourra
    monter le débit plus tard (voir kwiko-up).
    proxy_headers : derrière un reverse proxy, uvicorn remplace l'IP du client par celle de
    X-Forwarded-For — mais seulement si le proxy est dans `forwarded_allow_ips` (sinon n'importe qui
    pourrait falsifier son IP et contourner le rate limit).
    """
    global server
    config = uvicorn.Config(
        app, host=host, port=port, loop=get_loop(), use_colors=True, workers=1,
        proxy_headers=True, forwarded_allow_ips=FORWARDED_ALLOW_IPS,
    )
    server = uvicorn.Server(config=config)
    th = threading.Thread(target=server.run, daemon=True)
    return th, server


def stop(th: threading.Thread, timeout: int = 5):
    """Arrête proprement le thread serveur."""
    print("Arrêt du serveur...")
    th.join(timeout)
    print("Serveur arrêté.")


def request_shutdown():
    """Demande l'arrêt du serveur lancé par start(). Appel direct en mémoire : il n'existe plus
    d'endpoint HTTP pour ça (l'ancien GET /api/close arrêtait le serveur sans authentification)."""
    if server is not None:
        server.should_exit = True


def shutdown_atexit():
    """Enregistre l'arrêt du serveur à la sortie du programme."""
    atexit.register(request_shutdown)


if __name__ == "__main__":
    def _run():
        import uvicorn
        uvicorn.run(
            "kwiko.backend.api.main_api:app", host="0.0.0.0", port=8000, reload=True,
            workers=1, proxy_headers=True, forwarded_allow_ips=FORWARDED_ALLOW_IPS,
        )
    
    _run()