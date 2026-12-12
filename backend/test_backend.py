#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Wed Jul 22 00:02:04 2026

@author: hounsousamuel
"""

"""
Suite de tests pour le backend Kwiko.

Lancer avec :  pytest test_backend.py -v

Ce qui est mocké et pourquoi :
- LLMManager.generate  -> évite de vraiment appeler l'API Groq à chaque test (coût, réseau,
  lenteur, non-déterminisme des réponses générées).
- whatsapp_client.send_message -> évite de vraiment envoyer des messages WhatsApp pendant
  les tests (impossible sans token Meta réel + numéro de test, et on ne veut pas spammer).

Ce qui N'est PAS mocké :
- Le RAG (FAISS + ton modèle d'embedding local) -> tourne réellement, en local, sans réseau,
  donc pas besoin de le simuler : ça valide que la recherche sémantique fonctionne vraiment.
- La base de données -> SQLite en mémoire (":memory:"), recréée à zéro à chaque test.
"""

import os
import os
import sys
sys.path.insert(1, os.path.dirname(os.path.abspath(os.path.join(__file__, "..", ".."))))
# Variables d'environnement nécessaires AVANT d'importer quoi que ce soit du package kwiko
# (config.py les lit au chargement du module).
os.environ.setdefault("KWIKO_JWT_SECRET", "test-secret-key")
os.environ.setdefault("KWIKO_WHATSAPP_VERIFY_TOKEN", "test-verify-token")
os.environ.setdefault("KWIKO_DB_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("GROQ_API_KEY_1", "clé-factice-jamais-vraiment-appelée")

import pytest
from fastapi.testclient import TestClient

from kwiko.backend.api.main_api import app
import kwiko.backend.api.router as router_mod
import kwiko.backend.api.whatsapp_client as wac_mod

@pytest.fixture
def sent_whatsapp_messages(monkeypatch):
    """Remplace l'envoi WhatsApp réel par un enregistrement en mémoire qu'on peut inspecter."""
    sent = []
 
    async def fake_send_message(phone_number_id, token, to, texte):
        sent.append({"phone_number_id": phone_number_id, "token": token, "to": to, "texte": texte})
        return {"messages": [{"id": "wamid.FAKE_OUT"}]}
 
    monkeypatch.setattr(wac_mod, "send_message", fake_send_message)
    monkeypatch.setattr(router_mod, "send_message", fake_send_message)
    return sent
 
 
@pytest.fixture
def client(monkeypatch, sent_whatsapp_messages):
    """TestClient avec le lifespan FastAPI déclenché (nécessaire pour app.state.*).
 
    IMPORTANT : router.py garde DB_MANAGER / RAG_ENGINE / LLM_MANAGER en singletons
    globaux (créés une seule fois par processus, cf. get_db()/get_rag()/get_llm()) —
    un bon choix en production, mais qui fait que pytest (un seul processus) reculait
    au premier objet créé dans tous les tests suivants, sans vraiment repartir d'une
    base vide malgré ":memory:". On force ici la réinitialisation avant chaque test
    pour une isolation réelle, indépendante de l'ordre d'exécution.
    """
    monkeypatch.setattr(router_mod, "DB_MANAGER", None)
    monkeypatch.setattr(router_mod, "RAG_ENGINE", None)
    monkeypatch.setattr(router_mod, "LLM_MANAGER", None)
    # Le limiter (20 req/min) est un singleton en mémoire partagé par tous les tests : on remet les
    # compteurs à zéro, sinon la suite finit par recevoir des 429 qui n'ont rien à voir avec le test.
    router_mod.limiter.reset()

    with TestClient(app) as c:
        # Le LLMManager est déjà instancié à ce stade (lifespan exécuté) -> on remplace
        # sa méthode generate() par une version prévisible, sans appel réseau réel.
        def fake_generate(system_prompt, prompt, max_tokens=1024):
            return "Réponse générée simulée pour les tests."
 
        monkeypatch.setattr(c.app.state.llm_manager, "generate", fake_generate)
        yield c
 
 
@pytest.fixture
def signup_payload():
    return {
        "entreprise_name": "Pharmacie Test",
        "email": "pharmacie@test.com",
        "password": "motdepasse123",
        "whatsapp_phone_number_id": "PNID_TEST",
        "whatsapp_token": "TOKEN_TEST",
        "faqs": (
            "Q: Quels sont vos horaires ?\n"
            "R: Nous sommes ouverts de 8h à 18h.\n\n"
            "Q: Livrez-vous à Cotonou ?\n"
            "R: Oui, sous 24h."
        ),
    }
 
 
# --- AUTH -------------------------------------------------------------------
 
def test_signup_creates_client_and_returns_token(client, signup_payload):
    r = client.post("/api/auth/signup", json=signup_payload)
    assert r.status_code == 201
    body = r.json()
    assert body["email"] == signup_payload["email"]
    assert "access_token" in body
 
 
def test_signup_duplicate_email_rejected(client, signup_payload):
    client.post("/api/auth/signup", json=signup_payload)
    r = client.post("/api/auth/signup", json=signup_payload)
    assert r.status_code == 406
 
 
def test_login_with_correct_password(client, signup_payload):
    client.post("/api/auth/signup", json=signup_payload)
    r = client.post("/api/auth/login", json={
        "email": signup_payload["email"],
        "password": signup_payload["password"],
    })
    assert r.status_code == 200
    assert "access_token" in r.json()
 
 
def test_login_with_wrong_password_rejected(client, signup_payload):
    client.post("/api/auth/signup", json=signup_payload)
    r = client.post("/api/auth/login", json={
        "email": signup_payload["email"],
        "password": "mauvais_mot_de_passe",
    })
    assert r.status_code == 401
 
 
def test_login_with_unknown_email_rejected(client):
    r = client.post("/api/auth/login", json={
        "email": "inconnu@test.com",
        "password": "peu_importe",
    })
    assert r.status_code == 401
 
 
# --- FAQ ---------------------------------------------------------------------
 
def test_faqs_created_at_signup_are_listable_with_correct_question_response(client, signup_payload):
    r = client.post("/api/auth/signup", json=signup_payload)
    token = r.json()["access_token"]
 
    r = client.post("/api/faqs/list", json={
        "email": signup_payload["email"],
        "password": signup_payload["password"],
        "token": token,
    })
    assert r.status_code == 200
    faqs = r.json()
    assert len(faqs) == 2
    # Vérifie que question et réponse ne sont jamais identiques (régression du bug
    # Q:/R: qu'on a corrigé)
    for faq in faqs:
        assert faq["question"] != faq["response"]
    assert any("horaires" in f["question"].lower() for f in faqs)
 
 
def test_add_faq_after_signup(client, signup_payload):
    r = client.post("/api/auth/signup", json=signup_payload)
    token = r.json()["access_token"]
 
    r = client.post("/api/faqs", json={
        "email": signup_payload["email"],
        "password": signup_payload["password"],
        "faqs": "Q: Acceptez-vous les paiements mobile money ?\nR: Oui, Moov et MTN.",
    })
    assert r.status_code == 201
 
    r = client.post("/api/faqs/list", json={
        "email": signup_payload["email"],
        "password": signup_payload["password"],
        "token": token,
    })
    assert len(r.json()) == 3  # 2 de la signup + 1 ajoutée
 
 
# --- WEBHOOK : vérification (GET) --------------------------------------------
 
def test_webhook_verification_success(client):
    r = client.get("/api/webhook", params={
        "hub.mode": "subscribe",
        "hub.verify_token": "test-verify-token",
        "hub.challenge": "123456",
    })
    assert r.status_code == 200
    assert r.json() == 123456
 
 
def test_webhook_verification_wrong_token_rejected(client):
    r = client.get("/api/webhook", params={
        "hub.mode": "subscribe",
        "hub.verify_token": "mauvais-token",
        "hub.challenge": "123456",
    })
    assert r.status_code == 403
 
 
def test_webhook_verification_missing_param_returns_422(client):
    r = client.get("/api/webhook", params={"hub.mode": "subscribe"})
    assert r.status_code == 422
 
 
# --- WEBHOOK : réception de messages (POST) ----------------------------------
 
def _payload_message(phone_number_id, wa_id, wamid, texte, nom="Client Test"):
    return {
        "entry": [{
            "changes": [{
                "value": {
                    "metadata": {"phone_number_id": phone_number_id},
                    "contacts": [{"profile": {"name": nom}, "wa_id": wa_id}],
                    "messages": [{"id": wamid, "type": "text", "text": {"body": texte}}],
                }
            }]
        }]
    }
 
 
def test_webhook_message_triggers_rag_and_sends_reply(client, signup_payload, sent_whatsapp_messages):
    client.post("/api/auth/signup", json=signup_payload)
 
    payload = _payload_message(
        phone_number_id=signup_payload["whatsapp_phone_number_id"],
        wa_id="22987000000",
        wamid="wamid.TEST1",
        texte="vous ouvrez à quelle heure ?",
    )
    r = client.post("/api/webhook", json=payload)
    assert r.status_code == 200
    assert len(sent_whatsapp_messages) == 1
    assert sent_whatsapp_messages[0]["to"] == "22987000000"
    assert sent_whatsapp_messages[0]["phone_number_id"] == signup_payload["whatsapp_phone_number_id"]
 
 
def test_webhook_duplicate_wamid_is_ignored(client, signup_payload, sent_whatsapp_messages):
    client.post("/api/auth/signup", json=signup_payload)
 
    payload = _payload_message(
        phone_number_id=signup_payload["whatsapp_phone_number_id"],
        wa_id="22987000000",
        wamid="wamid.DUPLICATE",
        texte="Test anti-doublon",
    )
    client.post("/api/webhook", json=payload)
    client.post("/api/webhook", json=payload)  # rejoué, simulateur de retry Meta
 
    assert len(sent_whatsapp_messages) == 1  # pas 2
 
 
def test_webhook_unknown_phone_number_id_ignored_gracefully(client, sent_whatsapp_messages):
    payload = _payload_message(
        phone_number_id="PNID_JAMAIS_ENREGISTRE",
        wa_id="22900000000",
        wamid="wamid.UNKNOWN",
        texte="Test",
    )
    r = client.post("/api/webhook", json=payload)
    assert r.status_code == 200  # ne doit jamais planter, même pour un client inconnu
    assert len(sent_whatsapp_messages) == 0
 
 
def test_webhook_status_event_is_ignored(client):
    """Un accusé de réception (statuses) ne doit jamais faire planter le endpoint."""
    payload = {
        "entry": [{
            "changes": [{
                "value": {
                    "metadata": {"phone_number_id": "PNID_TEST"},
                    "statuses": [{"id": "wamid.OUT", "status": "delivered"}],
                }
            }]
        }]
    }
    r = client.post("/api/webhook", json=payload)
    assert r.status_code == 200
 
 
def test_webhook_non_text_message_is_ignored(client, signup_payload, sent_whatsapp_messages):
    client.post("/api/auth/signup", json=signup_payload)
    payload = {
        "entry": [{
            "changes": [{
                "value": {
                    "metadata": {"phone_number_id": signup_payload["whatsapp_phone_number_id"]},
                    "contacts": [{"profile": {"name": "X"}, "wa_id": "22900000001"}],
                    "messages": [{"id": "wamid.IMG1", "type": "image", "image": {"id": "IMG_ID"}}],
                }
            }]
        }]
    }
    r = client.post("/api/webhook", json=payload)
    assert r.status_code == 200
    assert len(sent_whatsapp_messages) == 0  # MVP : le texte uniquement est géré
 

if __name__ == "__main__":
    sys.exit(
        pytest.main([
            __file__,
            "-v",
            "-p no:logfire",
            "--tb=short",
        ])
    )

# =============================================================================
# CORRECTIFS DE L'AUDIT (sécurité + bugs de logique)
# =============================================================================

import hashlib
import hmac
import json
import socket
import sqlite3
import threading
import time

import httpx
from jose import jwt as jose_jwt

import kwiko.backend.api.main_api as main_mod
from kwiko.backend.config import INDEX_DIR, TOKEN_MAX_SESSION, TOKEN_REFRESH_GRACE
from kwiko.backend.utils.jwt_utils import create_token


def _signup(client, payload):
    r = client.post("/api/auth/signup", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def _second_payload(signup_payload):
    return {**signup_payload, "entreprise_name": "Boutique Deux", "email": "deux@test.com",
            "whatsapp_phone_number_id": "PNID_DEUX"}


def _token_for(client_id, minutes=60, auth_time=None):
    return create_token(
        data={"username": str(client_id)}, key=router_mod.JWT_SECRET_KEY, exp=minutes, not_before=0,
        algorithm=router_mod.JWT_ALGORITHM, auth_time=auth_time,
    )


# --- chemin d'index (écriture de fichiers hors du dossier) -------------------

@pytest.mark.parametrize("nom", [
    "../../../../tmp/kwiko_pwn", "/tmp/kwiko_pwn_abs", "..", "a/../../b", "Ma Boutique éàü", "", "x" * 500,
])
def test_index_path_stays_inside_index_dir(nom):
    p = router_mod._create_index_path(email="a@b.com", entreprise_name=nom)
    assert os.path.dirname(p) == os.path.abspath(INDEX_DIR)
    assert p.endswith(".faiss")


def test_index_path_differs_per_email_even_with_same_name():
    a = router_mod._create_index_path("a@b.com", "Boutique")
    b = router_mod._create_index_path("c@d.com", "Boutique")
    assert a != b


def test_signup_with_traversal_name_stays_in_index_dir(client, signup_payload):
    signup_payload["entreprise_name"] = "../../../../tmp/kwiko_pwn_signup"
    _signup(client, signup_payload)
    # l'index a bien été créé, mais DANS le dossier des index, sous un nom nettoyé
    assert any("kwiko_pwn_signup" in f for f in os.listdir(INDEX_DIR))


# --- /api/close supprimé ------------------------------------------------------

def test_api_close_endpoint_is_gone(client):
    r = client.get("/api/close")
    assert r.status_code == 404


def test_start_uses_one_worker_and_proxy_headers():
    th, srv = main_mod.start(main_mod.app, host="127.0.0.1", port=0)
    assert srv.config.workers == 1
    assert srv.config.proxy_headers is True
    assert srv.config.forwarded_allow_ips == "127.0.0.1"


# --- catch-all : fichiers du build React -------------------------------------

@pytest.fixture
def fake_build(tmp_path, monkeypatch):
    build = tmp_path / "dist"
    build.mkdir()
    (build / "index.html").write_text("<html>INDEX</html>")
    (build / "config.json").write_text('{"ok": true}')
    (tmp_path / "secret.txt").write_text("TOP SECRET")
    (build / "lien_sortant.txt").symlink_to(tmp_path / "secret.txt")
    monkeypatch.setattr(main_mod, "REACT_EXISTS", True)
    monkeypatch.setattr(main_mod, "BUILD_DIR", str(build))
    monkeypatch.setattr(main_mod, "INDEX_HTML", str(build / "index.html"))
    return build


def test_catch_all_serves_build_files_and_spa(client, fake_build):
    assert client.get("/config.json").json() == {"ok": True}
    assert "INDEX" in client.get("/dashboard").text          # route React Router -> index.html
    assert client.get("/absent.js").status_code == 404       # vrai 404 pour un fichier manquant


@pytest.mark.parametrize("chemin", [
    "/static/../../secret.txt", "/%2e%2e/secret.txt", "/static/%2e%2e/%2e%2e/secret.txt",
    "/static/..%2f..%2fsecret.txt", "/lien_sortant.txt",
])
def test_catch_all_refuses_paths_leaving_build_dir(client, fake_build, chemin):
    r = client.get(chemin)
    assert "TOP SECRET" not in r.text
    assert r.status_code in (404, 200)  # 200 = index.html de la SPA, jamais le fichier secret


def test_catch_all_without_react_build_returns_404_not_500(client, monkeypatch):
    monkeypatch.setattr(main_mod, "REACT_EXISTS", False)
    assert client.get("/static/app.js").status_code == 404


# --- tokens : expiration, refresh, identité ----------------------------------

def test_expired_token_is_rejected_on_protected_routes(client, signup_payload):
    me = _signup(client, signup_payload)
    body = {"email": signup_payload["email"], "password": signup_payload["password"]}

    ok = client.post("/api/faqs/list", json={**body, "token": me["access_token"]})
    assert ok.status_code == 200

    expired = _token_for(me["id"], minutes=-5)
    r = client.post("/api/faqs/list", json={**body, "token": expired})
    assert r.status_code == 401 and r.json()["detail"] == "TOKEN_EXPIRED"


def test_token_of_another_client_is_rejected(client, signup_payload):
    a = _signup(client, signup_payload)
    b = _signup(client, _second_payload(signup_payload))
    r = client.post("/api/faqs/list", json={
        "email": signup_payload["email"], "password": signup_payload["password"], "token": b["access_token"],
    })
    assert r.status_code == 401


def test_refresh_valid_token(client, signup_payload):
    me = _signup(client, signup_payload)
    r = client.post("/api/token/refresh", json={"email": signup_payload["email"], "token": me["access_token"]})
    assert r.status_code == 200 and r.json()["access_token"]


def test_refresh_accepts_token_expired_within_grace(client, signup_payload):
    me = _signup(client, signup_payload)
    token = _token_for(me["id"], minutes=-1)  # expiré depuis 1 minute, grâce = 30 min par défaut
    r = client.post("/api/token/refresh", json={"email": signup_payload["email"], "token": token})
    assert r.status_code == 200


def test_refresh_rejects_token_expired_beyond_grace(client, signup_payload):
    me = _signup(client, signup_payload)
    token = _token_for(me["id"], minutes=-(TOKEN_REFRESH_GRACE // 60 + 5))
    r = client.post("/api/token/refresh", json={"email": signup_payload["email"], "token": token})
    assert r.status_code == 401 and r.json()["detail"] == "TOKEN_EXPIRED"


def test_refresh_rejects_session_older_than_max(client, signup_payload):
    me = _signup(client, signup_payload)
    vieux_login = int(time.time()) - TOKEN_MAX_SESSION - 60
    token = _token_for(me["id"], minutes=60, auth_time=vieux_login)  # pas expiré, mais session trop vieille
    r = client.post("/api/token/refresh", json={"email": signup_payload["email"], "token": token})
    assert r.status_code == 401 and r.json()["detail"] == "SESSION_TOO_OLD"


def test_refresh_keeps_original_login_time(client, signup_payload):
    me = _signup(client, signup_payload)
    t0 = int(time.time()) - 3600
    token = _token_for(me["id"], minutes=60, auth_time=t0)
    r = client.post("/api/token/refresh", json={"email": signup_payload["email"], "token": token})
    nouveau = jose_jwt.get_unverified_claims(r.json()["access_token"])
    assert nouveau["auth_time"] == t0  # la chaîne de refresh ne "rajeunit" pas la session


def test_refresh_checks_identity(client, signup_payload):
    a = _signup(client, signup_payload)
    _signup(client, _second_payload(signup_payload))
    # token du client A présenté avec l'email du client B
    r = client.post("/api/token/refresh", json={"email": "deux@test.com", "token": a["access_token"]})
    assert r.status_code == 401


def test_refresh_rejects_forged_token(client, signup_payload):
    me = _signup(client, signup_payload)
    faux = jose_jwt.encode({"sub": str(me["id"]), "exp": int(time.time()) + 3600}, "mauvaise-cle", algorithm="HS256")
    r = client.post("/api/token/refresh", json={"email": signup_payload["email"], "token": faux})
    assert r.status_code == 401


# --- données renvoyées au navigateur -----------------------------------------

def test_client_me_does_not_expose_server_path(client, signup_payload):
    me = _signup(client, signup_payload)
    r = client.post("/api/client/me", json={
        "email": signup_payload["email"], "password": signup_payload["password"], "token": me["access_token"],
    })
    assert r.status_code == 200
    c = r.json()["client"]
    assert "index_path" not in c and "password_hash" not in c
    assert c["whatsapp_token"] == "TOKEN_TEST"  # le dashboard l'affiche (masqué par défaut côté UI)


def test_contact_and_message_details_do_not_expose_meta_token(client, signup_payload, sent_whatsapp_messages):
    me = _signup(client, signup_payload)
    client.post("/api/webhook", json=_payload_message(
        signup_payload["whatsapp_phone_number_id"], "22987000001", "wamid.EXPO1", "bonjour"))
    creds = {"email": signup_payload["email"], "password": signup_payload["password"], "token": me["access_token"]}
    contacts = client.post("/api/contacts/list", json={**creds, "contact_id": 0}).json()
    detail = client.post("/api/contacts/get", json={**creds, "contact_id": contacts[0]["id"]}).json()
    assert "whatsapp_token" not in detail["client"] and "index_path" not in detail["client"]


# --- inscription : rien n'est créé si la FAQ est invalide --------------------

def test_signup_with_invalid_faq_does_not_burn_the_email(client, signup_payload):
    mauvais = {**signup_payload, "faqs": "n'importe quoi sans Q: ni R:"}
    assert client.post("/api/auth/signup", json=mauvais).status_code == 406
    r = client.post("/api/auth/signup", json=signup_payload)  # même email, FAQ corrigée
    assert r.status_code == 201, r.text


# --- multi-tenant : un même numéro peut écrire à plusieurs PME ----------------

def test_same_customer_number_can_write_to_two_businesses(client, signup_payload, sent_whatsapp_messages):
    _signup(client, signup_payload)
    deux = _second_payload(signup_payload)
    _signup(client, deux)
    wa = "22987123456"
    client.post("/api/webhook", json=_payload_message(signup_payload["whatsapp_phone_number_id"], wa, "wamid.T1", "horaires ?"))
    client.post("/api/webhook", json=_payload_message(deux["whatsapp_phone_number_id"], wa, "wamid.T2", "horaires ?"))
    assert [m["phone_number_id"] for m in sent_whatsapp_messages] == ["PNID_TEST", "PNID_DEUX"]


def test_legacy_contact_table_is_migrated_and_keeps_rows(tmp_path):
    from kwiko.backend.core.db_manager import DBManager
    db_file = tmp_path / "legacy.db"
    DBManager(f"sqlite+aiosqlite:///{db_file}")  # crée le schéma courant
    con = sqlite3.connect(db_file)
    con.executescript("""
        DROP TABLE contact;
        CREATE TABLE contact (id INTEGER NOT NULL PRIMARY KEY, client_id INTEGER NOT NULL,
            whatsapp_num VARCHAR NOT NULL, name VARCHAR, created_at DATETIME NOT NULL,
            UNIQUE (whatsapp_num), FOREIGN KEY(client_id) REFERENCES client (id));
        CREATE INDEX ix_contact_client_id ON contact (client_id);
        CREATE INDEX ix_contact_whatsapp_num ON contact (whatsapp_num);
        INSERT INTO contact VALUES (1, 1, '22900', 'Ancien', '2026-01-01 00:00:00');
    """)
    con.close()

    DBManager(f"sqlite+aiosqlite:///{db_file}")  # redémarrage : la migration s'applique
    con = sqlite3.connect(db_file)
    assert con.execute("SELECT id, client_id, whatsapp_num, name FROM contact").fetchall() == [(1, 1, "22900", "Ancien")]
    con.execute("INSERT INTO contact VALUES (2, 2, '22900', 'Autre PME', '2026-01-02 00:00:00')")  # plus d'erreur
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO contact VALUES (3, 2, '22900', 'Doublon', '2026-01-03 00:00:00')")
    con.close()
    DBManager(f"sqlite+aiosqlite:///{db_file}")  # 2e redémarrage : sans effet, rien ne casse


# --- webhook : signature Meta -------------------------------------------------

def _signed(raw: bytes, secret: str) -> dict:
    sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature-256": f"sha256={sig}", "Content-Type": "application/json"}


def test_webhook_signature_enforced_when_secret_configured(client, signup_payload, sent_whatsapp_messages, monkeypatch):
    monkeypatch.setattr(router_mod, "WHATSAPP_APP_SECRET", "s3cret")
    _signup(client, signup_payload)
    raw = json.dumps(_payload_message(signup_payload["whatsapp_phone_number_id"], "22911", "wamid.SIG", "horaires")).encode()

    assert client.post("/api/webhook", content=raw, headers={"Content-Type": "application/json"}).status_code == 403
    assert client.post("/api/webhook", content=raw, headers=_signed(raw, "mauvais")).status_code == 403
    assert sent_whatsapp_messages == []

    assert client.post("/api/webhook", content=raw, headers=_signed(raw, "s3cret")).status_code == 200
    assert len(sent_whatsapp_messages) == 1


def test_webhook_without_secret_keeps_working(client, signup_payload, sent_whatsapp_messages):
    _signup(client, signup_payload)
    r = client.post("/api/webhook", json=_payload_message(signup_payload["whatsapp_phone_number_id"], "22922", "wamid.NOSIG", "horaires"))
    assert r.status_code == 200 and len(sent_whatsapp_messages) == 1


# --- RAG : seuil de distance --------------------------------------------------

def test_rag_distance_threshold_filters_irrelevant_faqs(client, signup_payload, monkeypatch):
    _signup(client, signup_payload)
    vus = []
    monkeypatch.setattr(client.app.state.llm_manager, "generate",
                        lambda system_prompt, prompt, max_tokens=1024: vus.append(system_prompt + prompt) or "ok")
    wa = signup_payload["whatsapp_phone_number_id"]

    client.post("/api/webhook", json=_payload_message(wa, "22933", "wamid.R1", "quels sont vos horaires"))
    assert "8h à 18h" in vus[-1]                      # sans seuil : la FAQ pertinente arrive au LLM

    monkeypatch.setattr(router_mod, "RAG_MAX_DISTANCE", 1e-6)
    client.post("/api/webhook", json=_payload_message(wa, "22933", "wamid.R2", "parlez moi de la lune"))
    assert "8h à 18h" not in vus[-1]                  # seuil strict : plus de FAQ hors sujet


# --- reverse proxy : l'IP vient de X-Forwarded-For (uvicorn, proxy de confiance) --

def test_rate_limit_ip_comes_from_x_forwarded_for():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    th, srv = main_mod.start(main_mod.app, host="127.0.0.1", port=port)
    th.start()
    try:
        for _ in range(100):
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        r = httpx.get(f"http://127.0.0.1:{port}/api/rate-limit-status", headers={"X-Forwarded-For": "203.0.113.7"})
        assert r.json()["ip"] == "203.0.113.7"
    finally:
        srv.should_exit = True
        th.join(5)


def test_webhook_accepts_signature_from_any_configured_secret(client, signup_payload, sent_whatsapp_messages, monkeypatch):
    monkeypatch.setattr(router_mod, "WHATSAPP_APP_SECRET", "secret_app_A, secret_app_B")  # une app Meta par client
    _signup(client, signup_payload)
    raw = json.dumps(_payload_message(signup_payload["whatsapp_phone_number_id"], "22944", "wamid.MULTI", "horaires")).encode()
    assert client.post("/api/webhook", content=raw, headers=_signed(raw, "secret_app_B")).status_code == 200
    assert client.post("/api/webhook", content=raw, headers=_signed(raw, "secret_app_C")).status_code == 403


# --- Sortie structurée du LLM (KWIKO_LLM_STRUCTURED) --------------------------------------------

from types import SimpleNamespace

import kwiko.backend.core.llm_manager as llm_mod


def _tool_response(arguments: str, name: str = "repondre_au_client"):
    call = SimpleNamespace(function=SimpleNamespace(name=name, arguments=arguments))
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[call]))])


def _manager_with(monkeypatch, replies):
    """LLMManager dont le client Groq est remplacé par une file de réponses (ou d'exceptions) prédéfinies."""
    queue = list(replies)
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        r = queue.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(llm_mod.LLMManager, "_make_client", lambda self: fake)
    monkeypatch.setattr(llm_mod, "RETRY_DELAY", 0)
    return llm_mod.LLMManager(), calls


def test_structured_output_is_validated_and_tool_is_forced(monkeypatch):
    mgr, calls = _manager_with(monkeypatch, [_tool_response('{"reponse": " Ouvert 8h-19h ", "faq_ids": [1, 1, 2], "info_trouvee": true}')])
    out = mgr.generate_structured("sys", "prompt")
    assert out.reponse == "Ouvert 8h-19h" and out.faq_ids == [1, 2]          # espaces retirés, doublons retirés
    assert calls[0]["tool_choice"] == {"type": "function", "function": {"name": "repondre_au_client"}}
    assert calls[0]["tools"][0]["function"]["parameters"]["required"] == ["reponse", "info_trouvee"]


def test_structured_info_not_found_clears_faq_ids(monkeypatch):
    mgr, _ = _manager_with(monkeypatch, [_tool_response('{"reponse": "Je ne sais pas", "faq_ids": [3], "info_trouvee": false}')])
    assert mgr.generate_structured("s", "p").faq_ids == []


def test_structured_retries_then_succeeds(monkeypatch):
    mgr, calls = _manager_with(monkeypatch, [_tool_response("{pas du json"), _tool_response('{"reponse": "ok", "info_trouvee": true}')])
    assert mgr.generate_structured("s", "p").reponse == "ok" and len(calls) == 2


@pytest.mark.parametrize("mauvaises", [
    ['{"reponse": "", "info_trouvee": true}', '{"info_trouvee": true}'],               # vide / champ manquant
    [Exception("400 tool_use_failed"), Exception("400 failed_generation")],            # erreurs Groq de génération d'outil
])
def test_structured_gives_up_with_clear_error(monkeypatch, mauvaises):
    mgr, _ = _manager_with(monkeypatch, [_tool_response(m) if isinstance(m, str) else m for m in mauvaises])
    with pytest.raises(llm_mod.StructuredOutputError):
        mgr.generate_structured("s", "p")


def test_structured_unrelated_error_is_not_swallowed(monkeypatch):
    mgr, _ = _manager_with(monkeypatch, [Exception("401 invalid api key")])
    with pytest.raises(Exception, match="401"):
        mgr.generate_structured("s", "p")


def test_text_mode_rotates_on_rate_limit_and_skips_decommissioned_model(monkeypatch):
    ok = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=" bonjour ", tool_calls=None))])
    mgr, calls = _manager_with(monkeypatch, [Exception("429 rate limit"), Exception("model foo has been decommissioned"), ok])
    assert mgr.generate("s", "p") == "bonjour"
    assert calls[0]["model"] == calls[1]["model"] != calls[2]["model"]      # 429 = même modèle ; décommissionné = suivant


def _structured_setup(client, signup_payload, monkeypatch, generate_structured):
    monkeypatch.setattr(router_mod, "LLM_STRUCTURED", True)
    monkeypatch.setattr(client.app.state.llm_manager, "generate_structured", generate_structured, raising=False)
    me = _signup(client, signup_payload)
    return {"email": signup_payload["email"], "password": signup_payload["password"], "token": me["access_token"]}


def _last_outgoing_faqs(client, creds, cid) -> list:
    msgs = client.post("/api/contacts/get", json={**creds, "contact_id": cid}).json()["messages"]
    sortant = [m for m in msgs if "entrant" not in str(m["direction"]).lower()][-1]
    return json.loads(sortant["faqs_used"]) if sortant["faqs_used"] else []


def test_router_structured_mode_keeps_only_faqs_really_used(client, signup_payload, monkeypatch, sent_whatsapp_messages):
    prompts = []
    def fake(system_prompt, prompt, max_tokens=1024):
        prompts.append(prompt)
        return llm_mod.ReponseKwiko(reponse="Ouvert de 8h à 18h.", faq_ids=[1, 99], info_trouvee=True)  # 99 = numéro inventé
    creds = _structured_setup(client, signup_payload, monkeypatch, fake)
    client.post("/api/webhook", json=_payload_message(signup_payload["whatsapp_phone_number_id"], "22955", "wamid.ST1", "horaires ?"))
    assert "[1] Q:" in prompts[0]                                            # FAQ numérotées dans le prompt
    assert sent_whatsapp_messages[-1]["texte"] == "Ouvert de 8h à 18h."
    cid = client.post("/api/contacts/list", json={**creds, "contact_id": 0}).json()[0]["id"]
    assert len(_last_outgoing_faqs(client, creds, cid)) == 1                                    # [99] ignoré, seule la FAQ n°1 est gardée


def test_router_structured_info_not_found_stores_no_faq(client, signup_payload, monkeypatch, sent_whatsapp_messages):
    fake = lambda s, p, max_tokens=1024: llm_mod.ReponseKwiko(reponse="Je n'ai pas cette info.", info_trouvee=False)
    creds = _structured_setup(client, signup_payload, monkeypatch, fake)
    client.post("/api/webhook", json=_payload_message(signup_payload["whatsapp_phone_number_id"], "22956", "wamid.ST2", "lune ?"))
    cid = client.post("/api/contacts/list", json={**creds, "contact_id": 0}).json()[0]["id"]
    assert _last_outgoing_faqs(client, creds, cid) == []


def test_router_structured_failure_falls_back_to_text_mode(client, signup_payload, monkeypatch, sent_whatsapp_messages):
    def broken(system_prompt, prompt, max_tokens=1024):
        raise llm_mod.StructuredOutputError("JSON cassé")
    _structured_setup(client, signup_payload, monkeypatch, broken)
    client.post("/api/webhook", json=_payload_message(signup_payload["whatsapp_phone_number_id"], "22957", "wamid.ST3", "horaires ?"))
    assert sent_whatsapp_messages[-1]["texte"] == "Réponse générée simulée pour les tests."   # generate() classique


def test_structured_mode_is_off_by_default():
    from kwiko.backend.config import LLM_STRUCTURED as defaut
    assert defaut is False
