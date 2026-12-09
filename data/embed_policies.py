"""Decoupe docs/politiques/*.md en passages (une section « ## » = un passage) et remplit policy_chunks.

Idempotent : les passages d'un document sont remplaces a chaque execution (source = nom du fichier).
Usage : docker compose up -d embeddings && python data/embed_policies.py [--dry-run]
"""

import argparse
import os
import re
import sys
from pathlib import Path

import psycopg

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE / "mcp_server"))
import embeddings  # noqa: E402

DOSSIER = RACINE / "docs" / "politiques"
DEFAULT_URL = "postgresql://microfinance:microfinance@localhost:5433/microfinance"


def decouper(fichier: Path) -> list[str]:
    """Un passage par section « ## », precede du titre du document (contexte pour l'embedding)."""
    texte = fichier.read_text(encoding="utf-8")
    titre = re.search(r"^# (.+)$", texte, re.M).group(1)
    sections = re.split(r"^## ", texte, flags=re.M)[1:]
    return [f"{titre} - {s.strip()}" for s in sections]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="affiche les passages sans modèle ni base")
    args = parser.parse_args()
    passages = [(f.name, p) for f in sorted(DOSSIER.glob("*.md")) for p in decouper(f)]
    if args.dry_run:
        for source, p in passages:
            print(f"[{source}] {len(p)} car. : {p[:70]!r}")
        print(f"{len(passages)} passages.")
        return 0
    vecteurs = embeddings.embedder([p for _, p in passages], "passage")
    with psycopg.connect(os.environ.get("DATABASE_URL", DEFAULT_URL)) as conn:
        for source in {s for s, _ in passages}:
            conn.execute("DELETE FROM policy_chunks WHERE source = %s", (source,))
        for (source, p), v in zip(passages, vecteurs):
            conn.execute(
                "INSERT INTO policy_chunks (source, contenu, embedding) VALUES (%s, %s, %s::vector)",
                (source, p, embeddings.vers_pgvector(v)),
            )
    print(f"{len(passages)} passages enregistrés dans policy_chunks.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
