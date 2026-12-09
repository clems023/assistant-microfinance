"""Client du service d'embeddings (docker/embeddings : multilingual-e5-large, dimension 1024 = policy_chunks).

Demarrage : docker compose up -d embeddings (premier lancement : build + telechargement du modele).
URL surchargeable via EMBEDDINGS_URL. Aucune dependance lourde cote Python.
"""

import json
import os
import urllib.error
import urllib.request

DIMENSION = 1024
URL = os.environ.get("EMBEDDINGS_URL", "http://127.0.0.1:8099/embed")


def embedder(textes: list[str], type_texte: str) -> list[list[float]]:
    """type_texte : « passage » (document) ou « query » (question)."""
    requete = urllib.request.Request(
        URL,
        data=json.dumps({"textes": textes, "type": type_texte}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(requete, timeout=120) as r:
            vecteurs = json.load(r)["vecteurs"]
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError("service d'embeddings injoignable (docker compose up -d embeddings)") from e
    if any(len(v) != DIMENSION for v in vecteurs):
        raise RuntimeError(f"dimension inattendue (attendu {DIMENSION})")
    return vecteurs


def vers_pgvector(vecteur: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vecteur) + "]"
