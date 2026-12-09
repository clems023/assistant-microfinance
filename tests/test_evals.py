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
