"""Tests de rechercher_politique (service d'embeddings simule) et des prets listes par rechercher_client."""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import psycopg
import pytest

from conftest import AGENT_1, AGENT_2, RESPONSABLE, TEST_URL
from test_e2e_mcp import executer

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mcp_server"))
from server import tronquer  # noqa: E402

DIM = 1024


def vecteur(axe: int) -> list[float]:
    v = [0.0] * DIM
    v[axe] = 1.0
    return v


class FauxEmbeddings(BaseHTTPRequestHandler):
    """Texte contenant « plafond » -> axe 0, sinon axe 1 (distance cosinus 0 ou 1)."""

    def do_POST(self):
        corps = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        vecteurs = [vecteur(0 if "plafond" in t else 1) for t in corps["textes"]]
        donnees = json.dumps({"vecteurs": vecteurs}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(donnees)))
        self.end_headers()
        self.wfile.write(donnees)

    def log_message(self, *_):
        pass


@pytest.fixture
def service_embeddings(monkeypatch):
    serveur = HTTPServer(("127.0.0.1", 0), FauxEmbeddings)
    threading.Thread(target=serveur.serve_forever, daemon=True).start()
    monkeypatch.setenv("EMBEDDINGS_URL", f"http://127.0.0.1:{serveur.server_port}/embed")
    yield
    serveur.shutdown()


@pytest.fixture
def politiques():
    long = "Le plafond " + "du premier prêt est fixé ainsi. " * 40
    with psycopg.connect(TEST_URL) as conn:
        conn.execute(
            "INSERT INTO policy_chunks (source, contenu, embedding) VALUES (%s, %s, %s::vector)",
            ("politique-test.md", long, json.dumps(vecteur(0))),
        )
    yield long
    with psycopg.connect(TEST_URL) as conn:
        conn.execute("TRUNCATE policy_chunks")


def appeler(user_id, outil, arguments):
    async def scenario(session):
        return (await session.call_tool(outil, arguments)).content[0].text

    return executer(user_id, scenario)


def test_tronquer_coupe_a_un_mot_et_ajoute_des_points():
    assert tronquer("mot " * 200, 400).endswith("…")
    assert len(tronquer("mot " * 200, 400)) <= 401
    assert tronquer("court   texte") == "court texte"


def test_politique_retourne_le_passage_pertinent_tronque(service_embeddings, politiques, audit):
    texte = appeler(RESPONSABLE, "rechercher_politique", {"question": "Quel plafond ?"})
    assert texte.startswith("[politique-test] Le plafond")
    assert len(texte) < 450 and texte.endswith("…")
    assert audit.last()[2:4] == ("rechercher_politique", "ok")


def test_politique_sans_passage_proche_repond_aucun_passage(service_embeddings, politiques):
    texte = appeler(RESPONSABLE, "rechercher_politique", {"question": "Une recette de cuisine"})
    assert texte == "Aucun passage pertinent dans les politiques."


def test_politique_question_trop_courte_est_journalisee_en_erreur(audit):
    texte = appeler(RESPONSABLE, "rechercher_politique", {"question": "a"})
    assert "trop courte" in texte
    assert audit.last()[3] == "erreur"


def test_politique_service_injoignable_donne_un_message_clair(monkeypatch, audit):
    monkeypatch.setenv("EMBEDDINGS_URL", "http://127.0.0.1:9/embed")
    texte = appeler(RESPONSABLE, "rechercher_politique", {"question": "Quel plafond ?"})
    assert texte.startswith("Recherche indisponible")
    assert audit.last()[3] == "erreur"


def test_rechercher_client_liste_les_prets_du_client():
    assert "| prêts : #1 en cours" in appeler(RESPONSABLE, "rechercher_client", {"nom": "Awa"})
    assert "#3 défaut" in appeler(RESPONSABLE, "rechercher_client", {"nom": "Esi"})
    assert "prêts : aucun" in appeler(RESPONSABLE, "rechercher_client", {"nom": "SansPret"})


def test_rechercher_client_agent_ne_voit_que_ses_prets():
    assert "#1 en cours" in appeler(AGENT_1, "rechercher_client", {"nom": "Awa"})
    assert appeler(AGENT_2, "rechercher_client", {"nom": "Awa"}) == "Aucun client trouvé."
    assert "SansPret" not in appeler(AGENT_1, "rechercher_client", {"nom": "Alpha"})


def test_prets_en_retard_donne_le_detail_par_statut():
    texte = appeler(RESPONSABLE, "prets_en_retard", {})
    assert texte.startswith("2 prêt(s) en retard (1 en retard, 1 défaut) :")
    assert "1 prêt(s) en retard (1 défaut)" in appeler(AGENT_1, "prets_en_retard", {})
