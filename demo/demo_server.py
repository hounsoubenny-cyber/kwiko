#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Serveur de DÉMO Kwiko : le vrai backend + le vrai frontend (frontend/dist), mais sans aucune clé externe.

Ce qui est réel : l'API, la base SQLite (fichier temporaire jeté à la fin), le RAG (FAISS + ton modèle
d'embedding local), l'authentification, le dashboard.
Ce qui est simulé : le LLM Groq (réponse tirée de la meilleure FAQ trouvée) et l'envoi WhatsApp (rien ne part
chez Meta). Résultat : démo et tests de bout en bout reproductibles, hors-ligne, sans coût.

Prérequis : le build du frontend  ->  cd frontend && npm ci && npm run build
Lancer     : python demo/demo_server.py [--port 8000]
"""
import argparse
import atexit
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _make_kwiko_importable() -> None:
    """Le code fait `from kwiko.backend...` : le dossier du dépôt doit s'appeler « kwiko ».
    Quel que soit son vrai nom (kwiko-up...), on crée un alias `kwiko` -> dépôt dans un dossier temporaire."""
    if ROOT.name == "kwiko":
        sys.path.insert(0, str(ROOT.parent))
        return
    alias_dir = Path(tempfile.mkdtemp(prefix="kwiko_alias_"))
    try:
        (alias_dir / "kwiko").symlink_to(ROOT, target_is_directory=True)
    except OSError:
        sys.exit(f"Impossible de créer l'alias de package. Renomme le dossier « {ROOT.name} » en « kwiko » et relance.")
    atexit.register(shutil.rmtree, alias_dir, True)
    sys.path.insert(0, str(alias_dir))


_STOP = {"quel", "quels", "quelle", "quelles", "sont", "vous", "vos", "votre", "nous", "avez", "est", "les", "des",
         "une", "que", "qui", "pour", "dans", "avec", "puis", "bonjour", "svp", "merci", "peut", "faire", "etes"}


def _mots(texte: str) -> set[str]:
    texte = unicodedata.normalize("NFD", texte.lower())
    texte = "".join(c for c in texte if unicodedata.category(c) != "Mn")  # sans accents
    return {m for m in re.findall(r"[a-z0-9]{3,}", texte) if m not in _STOP}


def _fake_generate(self, system_prompt: str, prompt: str, max_tokens: int = 1024) -> str:
    """Remplace l'appel Groq. Parmi les FAQ du prompt, prend celle dont la question partage le plus de mots avec
    celle du client (indépendant de la qualité de l'embedding) ; sinon répond « je n'ai pas l'information »."""
    time.sleep(0.6)  # petit délai, pour que la démo ressemble à un vrai appel LLM
    m = re.search(r"Question du client : (.+?)\n\nRéponse :", prompt, flags=re.DOTALL)
    question = _mots(m.group(1)) if m else set()
    meilleure, score = None, 0
    for q, r in re.findall(r"^Q: (.+)\nR: (.+)$", prompt, flags=re.MULTILINE):
        s = len(question & _mots(q))
        if s > score:
            meilleure, score = r.strip(), s
    if meilleure:
        return f"Bonjour 👋 {meilleure}"
    return "Je n'ai pas cette information pour le moment. Je vous invite à contacter directement l'entreprise 🙏"


def main() -> None:
    parser = argparse.ArgumentParser(description="Serveur de démo Kwiko (LLM et WhatsApp simulés)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    if not (ROOT / "frontend" / "dist" / "index.html").exists():
        sys.exit("Build du frontend introuvable. Lance d'abord :  cd frontend && npm ci && npm run build")

    # Variables lues par config.py au chargement : à définir AVANT tout import de kwiko.*
    tmp = Path(tempfile.mkdtemp(prefix="kwiko_demo_"))
    atexit.register(shutil.rmtree, tmp, True)
    os.environ["KWIKO_JWT_SECRET"] = "demo-secret-jamais-en-production"
    os.environ["KWIKO_WHATSAPP_VERIFY_TOKEN"] = "demo-verify-token"
    os.environ["KWIKO_DB_URL"] = f"sqlite+aiosqlite:///{tmp / 'demo.db'}"
    os.environ["GROQ_API_KEY_1"] = "cle-factice-jamais-appelee"
    os.environ.pop("KWIKO_WHATSAPP_APP_SECRET", None)

    _make_kwiko_importable()
    import uvicorn
    import kwiko.backend.api.router as router_mod
    from kwiko.backend.api.main_api import app
    from kwiko.backend.core import llm_manager

    llm_manager.LLMManager.generate = _fake_generate

    async def _fake_send(phone_number_id, token, to, texte):
        print(f"[démo] WhatsApp simulé -> {to} : {texte}")
        return {"messages": [{"id": f"wamid.DEMO_OUT_{int(time.time() * 1000)}"}]}

    router_mod.send_message = _fake_send

    # Le frontend lit /config.json pour trouver l'API (par défaut http://localhost:8000) : en démo, on le
    # fait pointer vers CE serveur, quel que soit le port choisi.
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    async def _config_json(request):
        return JSONResponse(
            {"API_BASE_URL": f"http://{args.host}:{args.port}", "WHATSAPP_VERIFY_TOKEN": "demo-verify-token"},
            headers={"Cache-Control": "no-store"},
        )

    app.router.routes.insert(0, Route("/config.json", _config_json))  # avant le catch-all

    print(f"✅ Démo Kwiko sur http://{args.host}:{args.port}  (LLM + WhatsApp simulés, base temporaire)")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
