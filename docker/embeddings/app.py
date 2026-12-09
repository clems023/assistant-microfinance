"""Service d'embeddings local (multilingual-e5-large, 1024 dim) : POST /embed {"textes": [...], "type": "query"|"passage"}.

Les vecteurs sont normalises (distance cosinus). Le modele e5 exige les prefixes « query: » / « passage: ».
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sentence_transformers import SentenceTransformer

modele = SentenceTransformer("intfloat/multilingual-e5-large")


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            corps = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            type_texte = corps["type"]
            if type_texte not in ("query", "passage"):
                raise ValueError("type")
            vecteurs = modele.encode(
                [f"{type_texte}: {t}" for t in corps["textes"]], normalize_embeddings=True
            )
            sortie, code = {"vecteurs": [v.tolist() for v in vecteurs]}, 200
        except (KeyError, ValueError, TypeError):
            sortie, code = {"erreur": "requete invalide"}, 400
        donnees = json.dumps(sortie).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(donnees)))
        self.end_headers()
        self.wfile.write(donnees)

    def do_GET(self):  # sonde de disponibilite
        self.send_response(200)
        self.end_headers()


ThreadingHTTPServer(("0.0.0.0", 8099), Handler).serve_forever()
