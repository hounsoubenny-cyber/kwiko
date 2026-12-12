#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Sun Jul 19 20:36:30 2026

@author: hounsousamuel
"""

import os
import sys
sys.path.insert(1, os.path.dirname(os.path.abspath(os.path.join(__file__, "..", "..", ".."))))
import time
import itertools
from groq import Groq
from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from kwiko.backend.config import MAX_RETRIES_PER_MODEL, RETRY_DELAY, MODEL_CASCADE, LLM_STRUCTURED_ATTEMPTS

class IAUnavailableError(Exception):
    pass

class StructuredOutputError(Exception):
    """Le modèle n'a pas produit d'appel d'outil valide (le router se replie alors sur le mode texte)."""


TOOL_NAME = "repondre_au_client"


class ReponseKwiko(BaseModel):
    """Sortie structurée du LLM : ce que Pydantic valide avant que quoi que ce soit parte sur WhatsApp."""
    reponse: str = Field(
        min_length=1, max_length=4000,  # WhatsApp refuse au-delà de 4096 caractères
        description="Message à envoyer au client sur WhatsApp : naturel, court, poli.",
    )
    faq_ids: list[int] = Field(
        default_factory=list,
        description="Numéros [n] des informations du contexte réellement utilisées pour répondre.",
    )
    info_trouvee: bool = Field(
        description="false si le contexte ne permet pas de répondre à la question, sinon true.",
    )

    @field_validator("reponse")
    @classmethod
    def _non_vide(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("réponse vide")
        return v

    @model_validator(mode="after")
    def _coherence(self):
        self.faq_ids = list(dict.fromkeys(self.faq_ids))  # sans doublons, ordre conservé
        if not self.info_trouvee:
            self.faq_ids = []  # pas d'info trouvée => aucune FAQ n'a servi
        return self

def _load_keys() -> list:
    load_dotenv()
    keys = []
    i = 1
    while True:
        k = os.getenv(f"GROQ_API_KEY_{i}")
        if not k:
            break
        keys.append(k.strip())
        i += 1
    if not keys:
        raise ValueError("Aucune clé Groq trouvée dans .env (GROQ_API_KEY_1, GROQ_API_KEY_2...)")
    return keys

class LLMManager:
    def __init__(self):
        self._keys  = _load_keys()
        self._cycle = itertools.cycle(self._keys)
        self._client = self._make_client()
        print(f"✅ LLMManager — {len(self._keys)} clé(s), cascade: {MODEL_CASCADE[0]} → fallbacks")

    def _make_client(self) -> Groq:
        return Groq(api_key=next(self._cycle))

    def _rotate(self):
        self._client = self._make_client()

    def _call(self, messages: list[dict], max_tokens: int, **extra):
        """Appel Groq avec cascade automatique clés -> modèles. Renvoie la réponse brute du SDK.
        Lève IAUnavailableError si tout échoue ; toute autre erreur (ex. 400) est relancée telle quelle."""
        for model in MODEL_CASCADE:
            self._client = self._make_client()

            for attempt in range(MAX_RETRIES_PER_MODEL * len(self._keys)):
                try:
                    return self._client.chat.completions.create(
                        model=model,
                        max_tokens=max_tokens,
                        messages=messages,
                        temperature=0.4,
                        **extra,
                    )

                except Exception as e:
                    err = str(e).lower()
                    if any(x in err for x in ["rate", "limit", "429", "quota", "capacity"]):
                        print(f"⚠️  Rate limit [{model}] clé {(attempt % len(self._keys)) + 1} — rotation...")
                        self._rotate()
                        time.sleep(RETRY_DELAY)
                    elif "model" in err and (("not found" in err) or ("deprecated" in err) or ("decommissioned" in err)):
                        print(f"⚠️  Modèle {model} indisponible, passage au suivant...")
                        break
                    else:
                        print(f"❌ Erreur Groq [{model}]: {e}")
                        raise

        raise IAUnavailableError("Toutes les clés et modèles Groq ont échoué. IA temporairement indisponible.")

    def generate(self, system_prompt: str, prompt: str, max_tokens: int = 1024) -> str:
        """Génère une réponse en texte libre (mode classique)."""
        response = self._call(
            [{"role": "system", "content": system_prompt}, {"role": "user", "content": prompt}],
            max_tokens,
        )
        return response.choices[0].message.content.strip()

    def generate_structured(self, system_prompt: str, prompt: str, max_tokens: int = 1024) -> ReponseKwiko:
        """Force le modèle à appeler l'outil `repondre_au_client` et valide ses arguments avec Pydantic.

        Même cascade clés/modèles que generate(). Si le modèle produit un appel d'outil invalide
        (JSON cassé, champ manquant, pas d'appel du tout, erreur "tool_use_failed" de Groq...), on réessaie
        LLM_STRUCTURED_ATTEMPTS fois puis on lève StructuredOutputError : l'appelant se replie sur generate().
        """
        tool = {
            "type": "function",
            "function": {
                "name": TOOL_NAME,
                "description": "Envoie la réponse finale au client WhatsApp. À appeler exactement une fois.",
                "parameters": ReponseKwiko.model_json_schema(),
            },
        }
        messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": prompt}]
        derniere_erreur: Exception | None = None

        for essai in range(1, max(1, LLM_STRUCTURED_ATTEMPTS) + 1):
            try:
                response = self._call(
                    messages, max_tokens,
                    tools=[tool], tool_choice={"type": "function", "function": {"name": TOOL_NAME}},
                )
                calls = response.choices[0].message.tool_calls or []
                if not calls or calls[0].function.name != TOOL_NAME:
                    raise StructuredOutputError("le modèle n'a pas appelé l'outil attendu")
                return ReponseKwiko.model_validate_json(calls[0].function.arguments)
            except IAUnavailableError:
                raise
            except (ValidationError, StructuredOutputError) as e:
                derniere_erreur = e
            except Exception as e:  # ex. 400 "tool_use_failed" côté Groq quand le modèle casse son JSON
                if any(x in str(e).lower() for x in ("tool_use_failed", "failed_generation", "tool call", "tool_call")):
                    derniere_erreur = e
                else:
                    raise
            print(f"⚠️  Sortie structurée invalide (essai {essai}/{LLM_STRUCTURED_ATTEMPTS}) : {str(derniere_erreur)[:200]}")

        raise StructuredOutputError(f"sortie structurée invalide : {str(derniere_erreur)[:200]}") from derniere_erreur

def create_message(
    question: str,
    faqs: list[dict[str, str]],
) -> tuple[str, str]:
    """
    Construit le (system_prompt, prompt) à donner à LLMManager.generate().

    - question : la question posée par le client final sur WhatsApp
    - faqs     : les FAQ les plus proches trouvées par le RAG, chacune sous la forme
                 {"question": "...", "response": "..."} (ou "reponse" selon ton schéma)
    """
    system_prompt = (
        "Tu es l'assistant WhatsApp d'une entreprise. Réponds au client de façon "
        "naturelle, courte et polie, en te basant UNIQUEMENT sur les informations "
        "fournies ci-dessous. Si aucune information ne permet de répondre à la "
        "question, dis simplement que tu n'as pas cette information et propose de "
        "contacter directement l'entreprise. N'invente jamais de détails absents "
        "du contexte fourni."
    )

    if faqs:
        contexte = "\n\n".join(
            f"Q: {f['question']}\nR: {f.get('response') or f.get('reponse', '')}"
            for f in faqs
        )
    else:
        contexte = "(Aucune information pertinente trouvée dans la base de connaissances.)"

    prompt = (
        f"Informations disponibles :\n{contexte}\n\n"
        f"Question du client : {question}\n\n"
        f"Réponse :"
    )

    return system_prompt, prompt


def create_message_structured(
    question: str,
    faqs: list[dict[str, str]],
) -> tuple[str, str]:
    """Comme create_message(), pour le mode « sortie structurée » : les FAQ sont numérotées [1], [2]...
    pour que le modèle puisse dire lesquelles il a utilisées (champ `faq_ids` de l'outil)."""
    system_prompt = (
        "Tu es l'assistant WhatsApp d'une entreprise. Réponds au client de façon naturelle, courte et polie, "
        "en te basant UNIQUEMENT sur les informations fournies ci-dessous. N'invente jamais de détails absents "
        "du contexte fourni. Tu réponds EXCLUSIVEMENT en appelant l'outil `" + TOOL_NAME + "` : "
        "`reponse` = le message à envoyer au client ; `faq_ids` = les numéros [n] des informations que tu as "
        "réellement utilisées ; `info_trouvee` = false si aucune information ne permet de répondre (dans ce cas, "
        "dis dans `reponse` que tu n'as pas cette information, propose de contacter directement l'entreprise, "
        "et laisse `faq_ids` vide)."
    )
    if faqs:
        contexte = "\n\n".join(
            f"[{i}] Q: {f['question']}\nR: {f.get('response') or f.get('reponse', '')}"
            for i, f in enumerate(faqs, start=1)
        )
    else:
        contexte = "(Aucune information pertinente trouvée dans la base de connaissances.)"

    prompt = (
        f"Informations disponibles :\n{contexte}\n\n"
        f"Question du client : {question}\n\n"
        f"Appelle l'outil `{TOOL_NAME}`."
    )
    return system_prompt, prompt
