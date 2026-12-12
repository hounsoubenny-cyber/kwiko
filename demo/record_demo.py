#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Démo Kwiko pilotée par Playwright : enregistre une VIDÉO du parcours complet ET vérifie chaque étape
(chaque `expect(...)` échoue si l'interface ne fait pas ce qu'on attend) -> la même commande sert de démo et
de test de bout en bout.

Parcours : inscription en 2 étapes (avec FAQ) -> dashboard -> ajout de FAQ + recherche -> messages WhatsApp
simulés (webhook) -> conversations avec réponses IA -> déconnexion -> mauvais mot de passe refusé -> reconnexion.

Installation (une fois) :   pip install playwright && python -m playwright install chromium
Usage :
    python demo/record_demo.py                  # lance seul le serveur de démo (LLM/WhatsApp simulés) et filme
    python demo/record_demo.py --fast           # vérifie tout très vite, sans pauses ni vidéo (test E2E)
    python demo/record_demo.py --mobile         # même parcours en format téléphone (390x844)
    python demo/record_demo.py --url http://localhost:8000   # contre un serveur déjà lancé (ex. ton vrai backend)
Sortie : demo/output/kwiko-demo.webm (+ .mp4 si ffmpeg est installé)
"""
import argparse
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

HERE = Path(__file__).resolve().parent

# --- Données du scénario ------------------------------------------------------------------------
ENTREPRISE = "Boutique Élégance Cotonou"
PASSWORD = "MotDePasse2026!"
FAQ_INIT = [
    ("Quels sont vos horaires d'ouverture ?", "Nous sommes ouverts du lundi au samedi, de 8h à 19h."),
    ("Quels moyens de paiement acceptez-vous ?", "Espèces à la livraison, MTN MoMo et Wave."),
]
FAQ_AJOUT = ("Livrez-vous à Cotonou ?", "Oui, livraison en moins de 3 heures à Cotonou pour 1 000 FCFA.")
CLIENTS = [  # (nom WhatsApp, numéro, question)
    ("Awa Dossou", "22997000001", "Bonjour, quels sont vos horaires d'ouverture svp ?"),
    ("Koffi Mensah", "22996000002", "Vous livrez à Cotonou ?"),
    ("Awa Dossou", "22997000001", "Et quels moyens de paiement acceptez-vous ?"),
]

# --- Surcouche vidéo : sous-titres + curseur visible (Playwright ne filme pas la souris) ---------
OVERLAY_JS = """
(() => {
  const mk = () => {
    if (document.getElementById('__demo_caption')) return;
    const cap = document.createElement('div'); cap.id = '__demo_caption';
    cap.style.cssText = 'position:fixed;left:50%;bottom:24px;transform:translateX(-50%);max-width:88%;padding:12px 22px;'
      + 'background:rgba(15,23,42,.94);color:#fff;font:600 19px system-ui,sans-serif;border-radius:999px;z-index:2147483647;'
      + 'border:2px solid #25D366;box-shadow:0 8px 30px rgba(0,0,0,.45);opacity:0;transition:opacity .25s;'
      + 'pointer-events:none;text-align:center';
    const dot = document.createElement('div'); dot.id = '__demo_cursor';
    dot.style.cssText = 'position:fixed;width:22px;height:22px;margin:-11px 0 0 -11px;border-radius:50%;background:rgba(37,211,102,.55);'
      + 'border:2px solid #fff;z-index:2147483647;pointer-events:none;transition:transform .12s;left:-50px;top:-50px';
    document.documentElement.append(cap, dot);
    addEventListener('mousemove', e => { dot.style.left = e.clientX + 'px'; dot.style.top = e.clientY + 'px'; }, true);
    addEventListener('mousedown', () => dot.style.transform = 'scale(1.8)', true);
    addEventListener('mouseup', () => dot.style.transform = 'scale(1)', true);
  };
  window.__caption = t => { mk(); const c = document.getElementById('__demo_caption'); c.textContent = t || ''; c.style.opacity = t ? 1 : 0; };
  if (document.readyState !== 'loading') mk(); else addEventListener('DOMContentLoaded', mk);
})();
"""


class Demo:
    def __init__(self, page: Page, base: str, fast: bool, suffix: str):
        self.page, self.base, self.fast, self.suffix = page, base, fast, suffix

    # pauses / sous-titres / frappe : inutiles (donc supprimés) en mode --fast
    def pause(self, ms: int) -> None:
        if not self.fast:
            self.page.wait_for_timeout(ms)

    def caption(self, text: str, ms: int = 1800) -> None:
        print(f"  • {text}")
        if not self.fast:
            self.page.evaluate("t => window.__caption && window.__caption(t)", text)
            self.page.wait_for_timeout(ms)

    def type(self, locator, text: str) -> None:
        locator.click()
        locator.fill("")  # certains champs sont préremplis d'exemples : on repart d'un champ vide
        if self.fast:
            locator.fill(text)
        else:
            locator.press_sequentially(text, delay=35)
        self.pause(250)

    def click(self, locator) -> None:
        locator.scroll_into_view_if_needed()
        locator.hover()
        self.pause(250)
        locator.click()

    def nav(self, cible: str) -> None:
        """Navigation du Header : libellés desktop ou mobile selon la taille d'écran."""
        noms = {"dashboard": r"Tableau de bord|Accueil", "faq": r"Base FAQ|^FAQs$", "contacts": r"Contacts & Chats|^Contacts$"}
        self.click(self.page.get_by_role("button", name=re.compile(noms[cible])).first)
        self.pause(900)

    def envoyer_message_whatsapp(self, phone_number_id: str, nom: str, numero: str, texte: str, n: int) -> None:
        """Simule Meta : POST /api/webhook avec le format réel d'un message entrant."""
        payload = {"entry": [{"changes": [{"value": {
            "metadata": {"phone_number_id": phone_number_id},
            "contacts": [{"profile": {"name": nom}, "wa_id": numero}],
            "messages": [{"id": f"wamid.DEMO.{self.suffix}.{n}", "type": "text", "text": {"body": texte}}],
        }}]}]}
        r = self.page.request.post(f"{self.base}/api/webhook", data=payload, timeout=60_000)
        assert r.ok, f"webhook refusé : {r.status} {r.text()}"


def run(page: Page, d: Demo, email: str, phone_id: str) -> None:
    p = page
    d.caption("Kwiko : votre assistant WhatsApp qui répond à vos clients, 24h/24", 2600)

    # 1) Inscription, étape 1 : identifiants + API Meta WhatsApp --------------------------------
    d.caption("1. Créez votre compte en 2 minutes")
    d.click(p.get_by_role("button", name="Inscrire votre entreprise"))
    expect(p.get_by_text("Étape 1 : Identifiants")).to_be_visible()
    d.type(p.get_by_placeholder("Ex: Boutique Elegance Cotonou"), ENTREPRISE)
    d.type(p.get_by_placeholder("contact@elegance.bj"), email)
    d.type(p.get_by_placeholder("••••••••••••"), PASSWORD)
    d.type(p.get_by_placeholder("Ex: 102938475610293"), phone_id)
    d.type(p.get_by_placeholder("EAAG..."), "EAAGdemo" + "x" * 40)
    d.click(p.get_by_role("button", name="Étape suivante : FAQ initiales"))

    # 2) Inscription, étape 2 : premières FAQ -------------------------------------------------------
    expect(p.get_by_text("Étape 2 : FAQ Initiales")).to_be_visible()
    d.caption("2. Ajoutez vos premières questions / réponses")
    d.click(p.get_by_role("button", name="Formulaire interactif"))
    questions = p.get_by_placeholder("Ex: Quels sont vos moyens de paiement ?")
    reponses = p.get_by_placeholder("Ex: Espèces à la livraison, MTN MoMo et Wave.")
    while questions.count() < len(FAQ_INIT):      # le formulaire démarre avec 2 exemples préremplis
        d.click(p.get_by_role("button", name="Ajouter une Q/R"))
    for i, (q, r) in enumerate(FAQ_INIT):
        d.type(questions.nth(i), q)
        d.type(reponses.nth(i), r)
    d.click(p.get_by_role("button", name="Terminer l'inscription"))

    # 3) Dashboard ----------------------------------------------------------------------------------
    expect(p.get_by_text(f"Bienvenue, {ENTREPRISE}")).to_be_visible(timeout=20_000)
    d.caption("Votre tableau de bord est prêt", 2200)
    p.mouse.wheel(0, 650)
    d.pause(1200)
    expect(p.get_by_text("Configuration WhatsApp PME")).to_be_visible()
    p.mouse.wheel(0, -650)

    # 4) Base FAQ : ajout + recherche -------------------------------------------------------------------
    d.caption("3. Enrichissez votre base de connaissances")
    d.nav("faq")
    expect(p.get_by_text("Base de Connaissances FAQ")).to_be_visible()
    for q, _ in FAQ_INIT:
        expect(p.get_by_text(q, exact=True).first).to_be_visible()   # exact : détecte un texte collé à un exemple
    d.click(p.get_by_role("button", name="Ajouter de nouvelles FAQ"))
    zone = p.get_by_placeholder(re.compile(r"^Q: Quels sont vos moyens de paiement"))
    d.type(zone, f"Q: {FAQ_AJOUT[0]}\nR: {FAQ_AJOUT[1]}")
    d.click(p.get_by_role("button", name="Ajouter à la base Kwiko"))
    expect(p.get_by_text(FAQ_AJOUT[0], exact=True).first).to_be_visible(timeout=20_000)
    d.caption("Nouvelle FAQ indexée : l'IA la retrouve par le sens, pas par les mots", 2200)
    d.type(p.get_by_placeholder(re.compile("Rechercher en temps réel")), "livraison")
    d.pause(1000)

    # 5) Messages WhatsApp des clients (simulés) -----------------------------------------------------------
    d.caption("4. Vos clients écrivent sur WhatsApp... Kwiko répond seul", 2200)
    d.nav("dashboard")
    for n, (nom, numero, texte) in enumerate(CLIENTS):
        d.envoyer_message_whatsapp(phone_id, nom, numero, texte, n)
        d.pause(500)

    # 6) Conversations ----------------------------------------------------------------------------------------
    d.nav("contacts")
    expect(p.get_by_text("Clients & Contacts WhatsApp")).to_be_visible()
    expect(p.get_by_text("Koffi Mensah").first).to_be_visible(timeout=15_000)
    d.caption("Toutes les conversations, par client", 2000)
    d.click(p.get_by_text("Awa Dossou").first)
    expect(p.get_by_text(CLIENTS[0][2]).first).to_be_visible(timeout=15_000)
    expect(p.get_by_text(f"Bonjour 👋 {FAQ_INIT[0][1]}", exact=True).first).to_be_visible()   # réponse = la bonne FAQ, intacte
    expect(p.get_by_text(f"Bonjour 👋 {FAQ_INIT[1][1]}", exact=True).first).to_be_visible()
    expect(p.get_by_text(re.compile("Réponse IA basée sur")).first).to_be_visible()
    d.caption("Chaque réponse indique les FAQ utilisées : rien n'est inventé", 3200)
    d.nav("contacts")
    d.click(p.get_by_text("Koffi Mensah").first)
    expect(p.get_by_text("moins de 3 heures").first).to_be_visible()
    d.pause(2200)

    # 7) Déconnexion, mauvais mot de passe, reconnexion ----------------------------------------------------------
    d.caption("5. Connexion sécurisée")
    d.click(p.get_by_role("button", name=re.compile("Déconnexion|Se déconnecter")).first)
    expect(p.get_by_role("button", name="Connexion à l'Espace Client")).to_be_visible()
    d.type(p.get_by_placeholder("votre-entreprise@domaine.com"), email)
    d.type(p.get_by_placeholder("••••••••••••"), "mauvais-mot-de-passe")
    d.click(p.get_by_role("button", name="Connexion à l'Espace Client"))
    expect(p.get_by_text(re.compile("incorrect", re.I)).first).to_be_visible(timeout=15_000)
    expect(p.get_by_text("Bienvenue")).to_have_count(0)
    d.caption("Mauvais mot de passe : accès refusé", 2000)
    d.caption("Avec le bon mot de passe : accès à votre espace", 1400)
    d.type(p.get_by_placeholder("••••••••••••"), PASSWORD)
    d.click(p.get_by_role("button", name="Connexion à l'Espace Client"))
    expect(p.get_by_text(f"Bienvenue, {ENTREPRISE}")).to_be_visible(timeout=20_000)
    d.caption("Kwiko : plus de messages manqués, plus de clients perdus ✅", 3000)


def verifications_api(base: str, page: Page) -> None:
    """Contrôles rapides côté API (non filmés) : les correctifs de l'audit tiennent bien."""
    assert page.request.get(f"{base}/api/close").status == 404, "/api/close doit avoir disparu"
    assert page.request.post(f"{base}/api/client/me", data={}).status in (401, 422), "route protégée sans identifiants"
    assert page.request.get(f"{base}/api/rate-limit-status").ok
    print("  ✔ contrôles API : /api/close absent, routes protégées OK")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_demo_server() -> tuple[subprocess.Popen, str]:
    port = _free_port()
    proc = subprocess.Popen([sys.executable, str(HERE / "demo_server.py"), "--port", str(port)])
    base = f"http://127.0.0.1:{port}"
    for _ in range(120):
        if proc.poll() is not None:
            sys.exit("Le serveur de démo s'est arrêté (voir les messages ci-dessus).")
        try:
            urllib.request.urlopen(f"{base}/health", timeout=1)
            return proc, base
        except OSError:
            time.sleep(0.5)
    proc.terminate()
    sys.exit("Le serveur de démo n'a pas démarré à temps.")


def main() -> None:
    ap = argparse.ArgumentParser(description="Démo + test E2E Kwiko (Playwright)")
    ap.add_argument("--url", help="Serveur déjà lancé. Sinon le serveur de démo est lancé automatiquement.")
    ap.add_argument("--fast", action="store_true", help="Sans pauses ni vidéo : test E2E rapide")
    ap.add_argument("--mobile", action="store_true", help="Format téléphone (390x844)")
    ap.add_argument("--headed", action="store_true", help="Affiche le navigateur")
    ap.add_argument("--out", default=str(HERE / "output"), help="Dossier de sortie de la vidéo")
    args = ap.parse_args()

    proc, base = (None, args.url.rstrip("/")) if args.url else _start_demo_server()
    suffix = str(int(time.time()))
    email = "contact@elegance.bj" if proc else f"contact-{suffix}@elegance.bj"      # unique si serveur partagé
    phone_id = "102938475610293" if proc else f"1029{suffix}"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    size = {"width": 390, "height": 844} if args.mobile else {"width": 1280, "height": 720}

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=not args.headed)
            ctx = browser.new_context(
                viewport=size, locale="fr-FR", is_mobile=args.mobile, has_touch=args.mobile,
                record_video_dir=None if args.fast else str(out / "_tmp"), record_video_size=size,
            )
            ctx.set_default_timeout(15_000)
            ctx.add_init_script(OVERLAY_JS)
            page = ctx.new_page()
            page.goto(base + "/")
            page.wait_for_load_state("networkidle")
            demo = Demo(page, base, args.fast, suffix)
            try:
                run(page, demo, email, phone_id)
                verifications_api(base, page)
            except Exception:
                page.screenshot(path=str(out / "echec.png"))
                print(f"❌ Échec : capture dans {out / 'echec.png'}")
                raise
            finally:
                video = page.video
                ctx.close()                       # la vidéo n'est écrite qu'à la fermeture du contexte
                browser.close()
            if video and not args.fast:
                webm = out / ("kwiko-demo-mobile.webm" if args.mobile else "kwiko-demo.webm")
                shutil.move(video.path(), webm)
                shutil.rmtree(out / "_tmp", ignore_errors=True)
                print(f"🎬 Vidéo : {webm}")
                if shutil.which("ffmpeg"):
                    mp4 = webm.with_suffix(".mp4")
                    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(webm), "-c:v", "libx264",
                                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(mp4)], check=True)
                    print(f"🎬 Vidéo MP4 : {mp4}")
        print("✅ Parcours complet vérifié")
    finally:
        if proc:
            proc.terminate()


if __name__ == "__main__":
    main()
