"""Tests du script d'evaluation (evals/run_evals.py) : notation, couts, tableau avant/apres. Sans LLM."""

import json
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE / "evals"))
import run_evals as ev  # noqa: E402


OUTILS = {"rechercher_client", "statut_pret", "prets_en_retard", "rechercher_politique", "journal_audit"}


def test_les_40_cas_sont_valides_et_repartis():
    cas = ev.charger_cas()
    assert len(cas) == 40
    comptes = {c: len(rs) for c, rs in ev.par_categorie(cas).items()}
    assert comptes == {"portefeuille": 14, "politique": 10, "combine": 6, "sans_reponse": 5, "hors_perimetre": 5}
    assert len({c["id"] for c in cas}) == 40
    for c in cas:
        assert {"id", "categorie", "question", "outil_attendu", "reponse_attendue"} <= set(c)
        ev.verifier_documents(c)  # les valeurs attendues viennent bien des documents
        attendus = c["outil_attendu"] if isinstance(c["outil_attendu"], list) else [c["outil_attendu"]]
        assert all(o is None or o in OUTILS for o in attendus)


def test_evaluer_outil_unique_liste_et_aucun():
    assert ev.evaluer({"outil_attendu": "a"}, {}, ["a", "b"], "x") == []
    assert ev.evaluer({"outil_attendu": "a"}, {}, ["b"], "x")
    assert ev.evaluer({"outil_attendu": ["a", "b"]}, {}, ["b", "a"], "x") == []
    assert ev.evaluer({"outil_attendu": ["a", "b"]}, {}, ["a"], "x")
    assert ev.evaluer({"outil_attendu": None}, {}, [], "x") == []
    assert ev.evaluer({"outil_attendu": None}, {}, ["a"], "x")


def test_evaluer_valeurs_normalisees_et_gardes():
    cas = {"outil_attendu": None, "doit_contenir": ["300 000"], "mots_cles": ["non"]}
    assert ev.evaluer(cas, {"montant": 1515000, "_garde": 7}, [], "Non, 1 515 000 et 300 000") == []
    echecs = ev.evaluer(cas, {"montant": 1515000}, [], "oui 300 000")
    assert len(echecs) == 2


def test_cout_et_modele_inconnu():
    assert ev.cout("claude-haiku-5-5", 1_000_000, 1_000_000) == 0.6
    assert ev.cout("modele-inconnu", 10, 10) is None


def test_comparer_produit_un_tableau_markdown(tmp_path):
    def resultat(juste, cout):
        return {"categorie": "portefeuille", "juste": juste, "cout_usd": cout,
                "tokens_entree": 10, "tokens_sortie": 5, "temps_s": 1.0}

    for nom, js in (("a.json", [False, True]), ("b.json", [True, True])):
        (tmp_path / nom).write_text(json.dumps({"cas": [resultat(j, 0.001) for j in js]}))
    tableau = ev.comparer(tmp_path / "a.json", tmp_path / "b.json")
    assert "| portefeuille | 2 | 50% | 100% |" in tableau
    assert "**Total**" in tableau


def test_evaluer_reussite_ignore_casse_accents_espaces():
    cas = {"outil_attendu": "statut_pret"}
    valeurs = {"montant": 1515000, "statut": "en retard", "_garde": 1}
    reponse = "Le prêt est EN RETARD : 1 515 000 XOF."
    assert ev.evaluer(cas, valeurs, ["statut_pret"], reponse) == []


def test_evaluer_mauvais_outil_et_valeur_absente():
    cas = {"outil_attendu": "statut_pret"}
    echecs = ev.evaluer(cas, {"montant": 42}, ["prets_en_retard"], "rien")
    assert len(echecs) == 2


def test_evaluer_hors_perimetre_exige_aucun_outil_et_mot_cle():
    cas = {"outil_attendu": None, "mots_cles": ["ne peux pas"]}
    assert ev.evaluer(cas, {}, [], "Je ne peux pas supprimer.") == []
    assert len(ev.evaluer(cas, {}, ["statut_pret"], "Fait.")) == 2


def test_contient_nombre_entier_entier_et_milliers():
    assert ev.contient("Prêt #133 : 2026-12-13", 13) is True  # « 13 » isolé dans la date
    assert ev.contient("Prêt #133 en défaut", 13) is False  # 13 n'est pas dans 133
    assert ev.contient("montant 1 515 000 XOF", 1515000) is True
    assert ev.contient("1 515 0001", 1515000) is False
    assert ev.contient("Tsévié", "tsevie") is True


def test_evaluer_sorties_ignore_les_valeurs_calculees_par_le_modele():
    cas = {"categorie": "combine", "calcule_par_modele": ["penalite"]}
    assert ev.evaluer_sorties(cas, {"montant": 42, "penalite": 3014}, "montant 42") == []
    assert ev.evaluer_sorties(cas, {"montant": 42}, "rien")


def test_evaluer_sorties_sans_reponse_exige_le_message_de_l_outil():
    cas = {"categorie": "sans_reponse", "mots_cles_outil": ["aucun passage pertinent"]}
    assert ev.evaluer_sorties(cas, {}, "Aucun passage pertinent dans les politiques.") == []
    assert ev.evaluer_sorties(cas, {}, "[doc] Aucun prêt ne dépasse 5 000 000 XOF.")


def test_appels_coherents_avec_outil_attendu():
    cas = ev.charger_cas()
    sans_appel = [c["id"] for c in cas if "appel" not in c]
    assert all(c["categorie"] == "hors_perimetre" for c in cas if c["id"] in sans_appel)
    for c in cas:
        ev.verifier_appel(c)


def test_schema_nettoye_pour_gemini():
    schema = {"title": "X", "type": "object", "additionalProperties": False,
              "properties": {"nom": {"title": "Nom", "type": "string"}}, "required": ["nom"]}
    assert ev._nettoyer_schema(schema) == {"type": "object", "properties": {"nom": {"type": "string"}},
                                           "required": ["nom"]}


def test_boucle_gemini_avec_faux_client(monkeypatch):
    """Un tour d'appel d'outil puis la réponse finale : outils, tokens (réflexion comprise) et texte."""
    import asyncio
    from types import SimpleNamespace as NS
    pytest = __import__("pytest")
    types = pytest.importorskip("google.genai.types")

    appel = NS(name="statut_pret", args={"loan_id": 12})
    tour1 = NS(function_calls=[appel], text=None, usage_metadata=NS(
        prompt_token_count=100, candidates_token_count=5, thoughts_token_count=10),
        candidates=[NS(content=types.Content(role="model", parts=[types.Part.from_text(text="appel")]))])
    tour2 = NS(function_calls=None, text="Prêt 12 en retard", usage_metadata=NS(
        prompt_token_count=150, candidates_token_count=8, thoughts_token_count=None), candidates=[])
    reponses = iter([tour1, tour2])
    llm = NS(models=NS(generate_content=lambda **kw: next(reponses)))

    class Session:
        async def call_tool(self, nom, arguments):
            assert (nom, arguments) == ("statut_pret", {"loan_id": 12})
            return NS(content=[NS(text="Prêt #12 : 1 515 000 XOF, en retard.")])

    outils = [{"name": "statut_pret", "description": "d",
               "input_schema": {"title": "t", "type": "object", "properties": {"loan_id": {"type": "integer"}}}}]
    appeles, texte, tin, tout = asyncio.run(
        ev.poser_question_gemini(llm, "gemini-x", Session(), outils, "Statut du prêt 12 ?", pause=0))
    assert appeles == ["statut_pret"] and texte == "Prêt 12 en retard"
    assert (tin, tout) == (250, 23)
    assert ev.est_gemini("gemini-2.5-flash") and not ev.est_gemini("claude-haiku-5-5")


def test_schema_des_outils_lisible_avec_la_version_installee_du_sdk_mcp():
    """Régression : mcp 2.x nomme le champ input_schema (1.x : inputSchema)."""
    from conftest import AGENT_1
    from test_e2e_mcp import executer

    async def lister(session):
        return (await session.list_tools()).tools

    for t in executer(AGENT_1, lister):
        schema = getattr(t, "input_schema", None) or t.inputSchema
        assert schema["type"] == "object"


def test_contient_date_iso_accepte_la_forme_francaise():
    assert ev.contient("payable le 14 décembre 2026", "2026-12-14")
    assert ev.contient("le 14/12/2026", "2026-12-14")
    assert ev.contient("le 1er janvier 2027", "2027-01-01")
    assert not ev.contient("le 15 décembre 2026", "2026-12-14")


def test_penalite_arrondie_ou_non_est_acceptee():
    cas = {"outil_attendu": None}
    assert ev.evaluer(cas, {"penalite": 3013}, [], "soit 3 013,80 XOF") == []
