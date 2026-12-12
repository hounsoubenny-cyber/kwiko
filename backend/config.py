#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Sun Jul 19 20:40:01 2026

@author: hounsousamuel
"""

import os, sys
sys.path.insert(1, os.path.dirname(os.path.abspath(os.path.join(__file__, "..", ".."))))
from dotenv import load_dotenv
from kwiko.backend.utils.env_utils import getenv_required

load_dotenv()
BASEDIR = os.path.abspath(
    os.path.dirname(__file__)
)

# =============================================================================
# LLM CONFIG
# =============================================================================
MODEL_CASCADE = [
    os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
    "llama-3.1-70b-versatile",
    "llama-3.1-8b-instant",
]

MAX_RETRIES_PER_MODEL = 3
RETRY_DELAY = 1.0

# Sortie structurée (optionnel) : au lieu de texte libre, le LLM est forcé d'appeler un outil dont les arguments
# (reponse, faq_ids, info_trouvee) sont validés par Pydantic. Si la sortie est invalide, repli automatique sur le
# mode texte classique. 0 = désactivé (défaut), 1 = activé.
LLM_STRUCTURED = os.getenv("KWIKO_LLM_STRUCTURED", "0").strip().lower() in ("1", "true", "yes", "on")
# Nombre d'essais (par appel) si le modèle produit un appel d'outil invalide, avant de se replier sur le mode texte.
LLM_STRUCTURED_ATTEMPTS = int(os.getenv("KWIKO_LLM_STRUCTURED_ATTEMPTS", "2"))
EMBEDDING_MODEL = os.path.abspath(
    os.path.join(
        BASEDIR,
        "model",
        "MODEL_BERT"
    )
)
if not os.path.exists(EMBEDDING_MODEL):
    raise RuntimeError("You should have an embedding model to start app")

try:
    from sentence_transformers import SentenceTransformer
    _tmp_model = SentenceTransformer(model_name_or_path=EMBEDDING_MODEL)
    DMODEL = _tmp_model.get_sentence_embedding_dimension()
    del _tmp_model
except Exception:
    raise RuntimeError("You embedding model is not acceptable")


# =============================================================================
# DB CONFIG
# =============================================================================
DB_URL = os.getenv("KWIKO_DB_URL", f"sqlite+aiosqlite:///{os.path.join(BASEDIR, 'data', 'kwiko.db')}")
INDEX_DIR = os.path.join(BASEDIR, "data", "faiss_indexes")
os.makedirs(INDEX_DIR, exist_ok=True)

# =============================================================================
# AUTH CONFIG
# =============================================================================

JWT_SECRET_KEY = getenv_required(
    key="KWIKO_JWT_SECRET",
    help_text="Clé secrète JWT (utilisez: openssl rand -hex 32)"
)
JWT_ALGORITHM = "HS256"
JWT_EXP_MINUTES = int(os.getenv("KWIKO_JWT_EXP_MINUTES", "60"))
JWT_NOT_BEFORE_SECONDS = 0
# Refresh : un token expiré depuis moins de TOKEN_REFRESH_GRACE secondes peut être renouvelé ;
# une session (depuis le vrai login) ne peut pas dépasser TOKEN_MAX_SESSION secondes.
TOKEN_REFRESH_GRACE = int(os.getenv("KWIKO_TOKEN_REFRESH_GRACE_MINUTES", "30")) * 60
TOKEN_MAX_SESSION = int(os.getenv("KWIKO_TOKEN_MAX_SESSION_HOURS", "12")) * 3600
LIMITE = 20

# =============================================================================
# API CONFIG
# =============================================================================

BUILD_DIR = os.path.abspath(os.path.join(BASEDIR, "..", "frontend", "dist"))
STATIC_DIR = os.path.join(BUILD_DIR, "static")
ASSETS_DIR = os.path.join(BUILD_DIR, "assets")
os.makedirs(STATIC_DIR, exist_ok=True)
INDEX_HTML = os.path.join(BUILD_DIR, "index.html")
REACT_EXISTS = os.path.exists(INDEX_HTML)
IP = "127.0.0.1"
PORT = 8000
API_IP = "127.0.0.1"
ALLOWED_ORIGINS = [
    f"http://{API_IP}:{PORT}",
    f"http://localhost:{PORT}",
    f"http://127.0.0.1:{PORT}",
    f"http://{IP}:{PORT}",
]

WHATSAPP_VERIFY_TOKEN = os.getenv("KWIKO_WHATSAPP_VERIFY_TOKEN", "un-secret-que-tu-choisis")
# "App Secret" de l'app Meta : sert à vérifier la signature X-Hub-Signature-256 des webhooks.
# Plusieurs apps Meta (une par client) : sépare les secrets par des virgules.
# Si défini, tout POST /webhook non signé (ou mal signé) est rejeté. Vide = pas de vérification (à éviter en prod).
WHATSAPP_APP_SECRET = os.getenv("KWIKO_WHATSAPP_APP_SECRET", "")

# Reverse proxy : uvicorn ne croit X-Forwarded-For que s'il vient de ces IP (défaut : le proxy local, ex. nginx/Caddy
# sur le même VPS). Mets l'IP du proxy, ou "*" UNIQUEMENT si l'API n'est joignable que via le proxy (ex. Hugging Face).
FORWARDED_ALLOW_IPS = os.getenv("KWIKO_FORWARDED_ALLOW_IPS", "127.0.0.1")

# Recherche FAQ : distance L2 maximale pour qu'une FAQ soit jugée pertinente (vide = pas de seuil).
# À calibrer avec ton modèle d'embedding sur de vraies questions (voir les distances loguées).
_rag_max = os.getenv("KWIKO_RAG_MAX_DISTANCE", "").strip()
RAG_MAX_DISTANCE = float(_rag_max) if _rag_max else None
