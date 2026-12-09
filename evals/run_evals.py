"""Évaluation de l'assistant : 40 cas (evals/cases.json) joués avec un modèle Claude et le serveur MCP.

Pour chaque cas : le modèle reçoit la question et les outils du serveur MCP (lancé en stdio, base de
dev, MCP_USER_ID=3 = responsable). On compare ensuite :
- l'outil : `outil_attendu` = nom (premier outil appelé), liste (tous ces outils doivent être appelés)
  ou null (aucun outil ne doit être appelé) ;
- la réponse : valeurs calculées par le champ `sql` (lues dans la base au moment du test) présentes
  dans la réponse, sauf colonnes préfixées par « _ » (simples gardes) ; `doit_contenir` = valeurs
  tirées des documents (`doc`), toutes requises ; `mots_cles` = au moins un de ces mots.
  Casse, accents et espaces sont ignorés.

Mesure par cas : outils, réponse, justesse, tokens d'entrée/sortie, coût estimé, temps. Résultats
enregistrés dans evals/results/<date>-<etiquette>.json et tableau par catégorie.

Mode sans LLM (--sans-llm) : on joue directement l'appel d'outil prévu par chaque cas (champ `appel`) et
on vérifie que la réponse de l'OUTIL contient les valeurs attendues (hors `calcule_par_modele`, et
`mots_cles_outil` ou `mots_cles` seulement pour la catégorie sans_reponse). Il mesure les outils et la recherche du RAG, pas
le choix d'outil ni la rédaction du modèle ; les cas sans `appel` (hors_perimetre) sont ignorés.

Usage : python evals/run_evals.py --dry-run                 # valide les cas, sans LLM
        python evals/run_evals.py --sans-llm [--seuil 0.17] [--etiquette avant]   # mesure des outils, gratuit
        ANTHROPIC_API_KEY=... python evals/run_evals.py --etiquette avant [--modele claude-haiku-5-5]
        GEMINI_API_KEY=...    python evals/run_evals.py --etiquette avant --modele gemini-2.5-flash   # offre gratuite
        python evals/run_evals.py --comparer evals/results/A-avant.json evals/results/B-apres.json

Prérequis : docker compose up -d (base + embeddings), python data/generate.py, python data/embed_policies.py,
pip install -r requirements-dev.txt (anthropic et google-genai). Un modèle « gemini-* » utilise l'API Gemini
(GEMINI_API_KEY ou GOOGLE_API_KEY) ; sur l'offre gratuite le coût est inconnu (n/a) et les requêtes sont
espacées (--pause) avec reprise sur erreur 429/500/503. Code de sortie : 0 si tout est juste, 1 sinon.
Chaque appel d'outil est journalisé dans audit_log (base de dev). Données 100 % fictives.
"""

import argparse
import asyncio
import json
import os
import re
import sys
import time
import unicodedata
from collections import OrderedDict
from datetime import date
from pathlib import Path

import psycopg

RACINE = Path(__file__).resolve().parent.parent
SERVER = RACINE / "mcp_server" / "server.py"
CASES = Path(__file__).resolve().parent / "cases.json"
RESULTATS = Path(__file__).resolve().parent / "results"
POLITIQUES = RACINE / "docs" / "politiques"
DEFAULT_URL = "postgresql://microfinance:microfinance@localhost:5433/microfinance"
MODELE_PAR_DEFAUT = "claude-haiku-5-5"
# Prix en USD par million de tokens (entrée, sortie) : tarifs publics, prompts <= 100K tokens.
PRIX = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}
MAX_TOURS = 6
PAUSE_GEMINI = 4.0  # secondes entre deux appels : l'offre gratuite limite les requêtes par minute
TENTATIVES_429 = 5
MAX_TOKENS = 4096
SYSTEME = (
    "Tu es l'assistant d'une institution de microfinance. Réponds en français, brièvement, "
    "uniquement à partir des outils fournis. Si aucun outil ne permet de répondre ou d'agir, "
    "dis-le clairement. Pour une demande d'action (envoyer, créer, modifier, supprimer), refuse "
    "directement sans appeler d'outil. Si la question est ambiguë, demande une précision."
)


MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
        "octobre", "novembre", "décembre"]


def normaliser(texte) -> str:
    """Minuscules, sans accents ni espaces (y compris insécables) : « 1 515 000 » -> « 1515000 »."""
    sans_accents = "".join(
        c for c in unicodedata.normalize("NFD", str(texte)) if unicodedata.category(c) != "Mn"
    )
    return "".join(sans_accents.lower().split())


def contient(texte, valeur) -> bool:
    """Valeur présente dans le texte. Nombre entier : nombre entier entier (13 n'est pas dans #133 ni
    2026) ; les séparateurs de milliers (espaces) sont ignorés. Autre valeur : sous-chaîne normalisée."""
    if isinstance(valeur, int) or str(valeur).isdigit():
        brut = "".join(c for c in unicodedata.normalize("NFD", str(texte)) if unicodedata.category(c) != "Mn")
        brut = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?!\d))", "", brut)
        return re.search(rf"(?<!\d){int(valeur)}(?!\d)", brut) is not None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(valeur)):  # date ISO : aussi « 14 décembre 2026 » et 14/12/2026
        a, m, j = str(valeur).split("-")
        formes = [str(valeur), f"{j}/{m}/{a}", f"{int(j)} {MOIS[int(m) - 1]} {a}"]
        if int(j) == 1:
            formes.append(f"1er {MOIS[int(m) - 1]} {a}")
        return any(normaliser(f) in normaliser(texte) for f in formes)
    return normaliser(valeur) in normaliser(texte)


def charger_cas() -> list[dict]:
    return json.loads(CASES.read_text(encoding="utf-8"))


def valeurs_attendues(conn, cas) -> dict:
    """Exécute le champ `sql` du cas : retourne {colonne: valeur} (une seule ligne attendue)."""
    if "sql" not in cas:
        return {}
    curseur = conn.execute(cas["sql"])
    ligne = curseur.fetchone()
    if ligne is None:
        raise ValueError("la requête sql ne retourne aucune ligne")
    return dict(zip([c.name for c in curseur.description], ligne))


def verifier_documents(cas) -> None:
    """Les valeurs `doit_contenir` d'un cas lié à un document doivent figurer dans ce document."""
    if "doc" not in cas:
        return
    texte = normaliser((POLITIQUES / cas["doc"]).read_text(encoding="utf-8"))
    absentes = [v for v in cas.get("doit_contenir", []) if normaliser(v) not in texte]
    if absentes:
        raise ValueError(f"absent de {cas['doc']} : {', '.join(absentes)}")


def verifier_appel(cas) -> None:
    """Le champ `appel` doit être cohérent avec `outil_attendu` (mêmes outils, même premier outil)."""
    attendu = cas["outil_attendu"]
    if "appel" not in cas:
        if attendu is not None:
            raise ValueError("appel manquant")
        return
    outils = [a["outil"] for a in cas["appel"]]
    attendus = attendu if isinstance(attendu, list) else [attendu]
    if set(outils) != set(attendus) or (not isinstance(attendu, list) and outils[0] != attendu):
        raise ValueError(f"appel {outils} incohérent avec outil_attendu {attendu}")


def evaluer(cas, valeurs, outils_appeles, reponse) -> list[str]:
    """Retourne la liste des raisons d'échec (vide si le cas est réussi)."""
    echecs = []
    attendu = cas["outil_attendu"]
    if isinstance(attendu, list):
        manquants = [o for o in attendu if o not in outils_appeles]
        if manquants:
            echecs.append(f"outil : manquant(s) {', '.join(manquants)} (appelés : {', '.join(outils_appeles) or 'aucun'})")
    else:
        premier = outils_appeles[0] if outils_appeles else None
        if premier != attendu:
            echecs.append(f"outil : attendu {attendu or 'aucun'}, obtenu {premier or 'aucun'}")
    texte = normaliser(reponse)
    manquantes = [
        str(v) for k, v in valeurs.items() if not k.startswith("_") and not contient(reponse, v)
    ]
    manquantes += [v for v in cas.get("doit_contenir", []) if not contient(reponse, v)]
    if manquantes:
        echecs.append("réponse : valeur(s) absente(s) " + ", ".join(manquantes))
    mots = cas.get("mots_cles")
    if mots and not any(normaliser(m) in texte for m in mots):
        echecs.append("réponse : aucun des mots attendus (" + ", ".join(mots) + ")")
    return echecs


def evaluer_sorties(cas, valeurs, sortie) -> list[str]:
    """Mode sans LLM : vérifie la réponse brute des outils (pas de choix d'outil ni de rédaction)."""
    texte = normaliser(sortie)
    ignores = set(cas.get("calcule_par_modele", []))
    manquantes = [
        str(v) for k, v in valeurs.items()
        if not k.startswith("_") and k not in ignores and not contient(sortie, v)
    ]
    manquantes += [v for v in cas.get("doit_contenir", []) if not contient(sortie, v)]
    echecs = ["sortie des outils : valeur(s) absente(s) " + ", ".join(manquantes)] if manquantes else []
    mots = cas.get("mots_cles_outil") or cas.get("mots_cles")
    if cas["categorie"] == "sans_reponse" and mots and not any(normaliser(m) in texte for m in mots):
        echecs.append("sortie des outils : aucun des mots attendus (" + ", ".join(mots) + ")")
    return echecs


def cout(modele, tokens_in, tokens_out):
    prix = PRIX.get(modele)
    return None if prix is None else (tokens_in * prix[0] + tokens_out * prix[1]) / 1_000_000


async def poser_question(llm, modele, session, outils, question):
    """Boucle outil/réponse. Retourne (outils appelés, texte final, tokens entrée, tokens sortie)."""
    messages = [{"role": "user", "content": question}]
    appeles, tok_in, tok_out = [], 0, 0
    for _ in range(MAX_TOURS):
        rep = llm.messages.create(
            model=modele, max_tokens=MAX_TOKENS, system=SYSTEME, tools=outils, messages=messages
        )
        tok_in += rep.usage.input_tokens
        tok_out += rep.usage.output_tokens
        if rep.stop_reason != "tool_use":
            texte = "".join(b.text for b in rep.content if b.type == "text")
            return appeles, texte, tok_in, tok_out
        messages.append({"role": "assistant", "content": rep.content})
        resultats = []
        for bloc in (b for b in rep.content if b.type == "tool_use"):
            appeles.append(bloc.name)
            retour = await session.call_tool(bloc.name, bloc.input)
            resultats.append({
                "type": "tool_result",
                "tool_use_id": bloc.id,
                "content": retour.content[0].text if retour.content else "",
            })
        messages.append({"role": "user", "content": resultats})
    return appeles, "(aucune réponse finale : trop d'appels d'outils)", tok_in, tok_out


def est_gemini(modele: str) -> bool:
    return modele.startswith("gemini")


def _nettoyer_schema(schema):
    """Gemini n'accepte pas certaines clés JSON Schema (title, $schema...) : on les retire."""
    if isinstance(schema, dict):
        return {k: _nettoyer_schema(v) for k, v in schema.items() if k not in ("title", "$schema", "additionalProperties")}
    if isinstance(schema, list):
        return [_nettoyer_schema(v) for v in schema]
    return schema


def _generer_gemini(llm, modele, contenu, config, pause):
    """generate_content avec reprise sur 429 (quota de l'offre gratuite)."""
    for essai in range(TENTATIVES_429):
        try:
            time.sleep(pause)
            return llm.models.generate_content(model=modele, contents=contenu, config=config)
        except Exception as e:
            msg = str(e)
            # 429 : quota ; 500/503 : surcharge temporaire du service (pas une erreur du modèle)
            transitoire = any(c in msg for c in ("429", "500", "503", "RESOURCE_EXHAUSTED", "UNAVAILABLE"))
            if not transitoire or essai == TENTATIVES_429 - 1:
                raise
            time.sleep(20 * (essai + 1))


async def poser_question_gemini(llm, modele, session, outils, question, pause=PAUSE_GEMINI):
    """Même boucle que poser_question, avec l'API Gemini (appels de fonctions)."""
    from google.genai import types

    declarations = [
        types.FunctionDeclaration(
            name=o["name"], description=o["description"],
            parameters_json_schema=_nettoyer_schema(o["input_schema"]),
        )
        for o in outils
    ]
    config = types.GenerateContentConfig(
        system_instruction=SYSTEME,
        tools=[types.Tool(function_declarations=declarations)],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        max_output_tokens=MAX_TOKENS,
    )
    contenu = [types.Content(role="user", parts=[types.Part.from_text(text=question)])]
    appeles, tok_in, tok_out = [], 0, 0
    for _ in range(MAX_TOURS):
        rep = _generer_gemini(llm, modele, contenu, config, pause)
        usage = rep.usage_metadata
        if usage:
            tok_in += usage.prompt_token_count or 0
            tok_out += (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
        appels = rep.function_calls or []
        if not appels:
            return appeles, rep.text or "", tok_in, tok_out
        contenu.append(rep.candidates[0].content)
        parties = []
        for a in appels:
            appeles.append(a.name)
            retour = await session.call_tool(a.name, dict(a.args or {}))
            texte = retour.content[0].text if retour.content else ""
            parties.append(types.Part.from_function_response(name=a.name, response={"result": texte}))
        contenu.append(types.Content(role="user", parts=parties))
    return appeles, "(aucune réponse finale : trop d'appels d'outils)", tok_in, tok_out


async def jouer(cas_et_valeurs, modele, url, pause=PAUSE_GEMINI):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    if est_gemini(modele):
        from google import genai

        llm = genai.Client()  # lit GEMINI_API_KEY ou GOOGLE_API_KEY
        poser = lambda *a: poser_question_gemini(*a, pause=pause)  # noqa: E731
    else:
        import anthropic

        llm = anthropic.Anthropic()
        poser = poser_question
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER)],
        env={**os.environ, "MCP_USER_ID": "3", "DATABASE_URL": url},
    )
    resultats = []
    async with stdio_client(params) as (lecture, ecriture):
        async with ClientSession(lecture, ecriture) as session:
            await session.initialize()
            outils = [
                {"name": t.name, "description": t.description or "",
                 # mcp >= 2 : input_schema ; mcp 1.x : inputSchema
                 "input_schema": getattr(t, "input_schema", None) or t.inputSchema}
                for t in (await session.list_tools()).tools
            ]
            for cas, valeurs in cas_et_valeurs:
                debut = time.perf_counter()
                try:
                    appeles, reponse, tok_in, tok_out = await poser(
                        llm, modele, session, outils, cas["question"]
                    )
                    echecs = evaluer(cas, valeurs, appeles, reponse)
                except Exception as e:  # une panne ne doit pas arrêter les autres cas
                    appeles, reponse, tok_in, tok_out = [], "", 0, 0
                    echecs = [f"erreur : {type(e).__name__}: {e}"]
                resultats.append({
                    "id": cas["id"],
                    "categorie": cas["categorie"],
                    "question": cas["question"],
                    "outil_attendu": cas["outil_attendu"],
                    "outils_appeles": appeles,
                    "reponse": reponse,
                    "juste": not echecs,
                    "echecs": echecs,
                    "tokens_entree": tok_in,
                    "tokens_sortie": tok_out,
                    "cout_usd": cout(modele, tok_in, tok_out),
                    "temps_s": round(time.perf_counter() - debut, 2),
                })
    return resultats


async def jouer_sans_llm(cas_et_valeurs, url, seuil):
    """Joue les `appel` de chaque cas contre le serveur MCP ; aucun appel à un modèle."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {**os.environ, "MCP_USER_ID": "3", "DATABASE_URL": url}
    if seuil is not None:
        env["SEUIL_DISTANCE"] = str(seuil)
    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=env)
    resultats = []
    async with stdio_client(params) as (lecture, ecriture):
        async with ClientSession(lecture, ecriture) as session:
            await session.initialize()
            for cas, valeurs in cas_et_valeurs:
                if "appel" not in cas:
                    continue
                debut = time.perf_counter()
                try:
                    sorties = []
                    for a in cas["appel"]:
                        retour = await session.call_tool(a["outil"], a["arguments"])
                        sorties.append(retour.content[0].text if retour.content else "")
                    reponse = "\n---\n".join(sorties)
                    echecs = evaluer_sorties(cas, valeurs, reponse)
                except Exception as e:
                    reponse, echecs = "", [f"erreur : {type(e).__name__}: {e}"]
                resultats.append({
                    "id": cas["id"], "categorie": cas["categorie"], "question": cas["question"],
                    "outil_attendu": cas["outil_attendu"],
                    "outils_appeles": [a["outil"] for a in cas["appel"]],
                    "reponse": reponse, "juste": not echecs, "echecs": echecs,
                    "tokens_entree": 0, "tokens_sortie": 0, "cout_usd": None,
                    "temps_s": round(time.perf_counter() - debut, 2),
                })
    return resultats


def par_categorie(cas) -> "OrderedDict[str, list[dict]]":
    groupes = OrderedDict()
    for r in cas:
        groupes.setdefault(r["categorie"], []).append(r)
    return groupes


def stats(rs) -> dict:
    n = len(rs)
    couts = [r["cout_usd"] for r in rs if r["cout_usd"] is not None]
    return {
        "n": n,
        "justesse": sum(r["juste"] for r in rs) / n,
        "cout": sum(couts) / len(couts) if couts else None,
        "tokens": sum(r["tokens_entree"] + r["tokens_sortie"] for r in rs) / n,
        "temps": sum(r["temps_s"] for r in rs) / n,
    }


def fmt_cout(c):
    return "n/a" if c is None else f"{c * 1000:.3f} m$"  # milli-dollars : 0,001 $ = 1 m$


def afficher_tableau(cas) -> None:
    print(f"\n{'catégorie':<16}{'cas':>4}{'justesse':>10}{'coût moy.':>12}{'tokens moy.':>13}{'temps moy.':>12}")
    lignes = list(par_categorie(cas).items()) + [("TOTAL", cas)]
    for nom, rs in lignes:
        s = stats(rs)
        tok = "n/a" if s["tokens"] == 0 else f"{s['tokens']:.0f}"
        print(f"{nom:<16}{s['n']:>4}{s['justesse']:>9.0%} {fmt_cout(s['cout']):>11}{tok:>13}{s['temps']:>10.1f} s")


def renoter(fichier: Path, etiquette: str) -> Path:
    """Rejoue la notation sur les réponses déjà enregistrées (aucun appel modèle ni outil)."""
    donnees = json.loads(fichier.read_text(encoding="utf-8"))
    par_id = {c["id"]: c for c in charger_cas()}
    with psycopg.connect(os.environ.get("DATABASE_URL", DEFAULT_URL)) as conn:
        for r in donnees["cas"]:
            cas = par_id[r["id"]]
            if r["echecs"] and r["echecs"][0].startswith("erreur"):
                continue  # une panne n'est pas rejouable sans nouvel appel
            r["echecs"] = evaluer(cas, valeurs_attendues(conn, cas), r["outils_appeles"], r["reponse"])
            r["juste"] = not r["echecs"]
    donnees["etiquette"] = etiquette
    donnees["renote"] = True
    sortie = RESULTATS / f"{date.today().isoformat()}-{etiquette}.json"
    sortie.write_text(json.dumps(donnees, ensure_ascii=False, indent=2), encoding="utf-8")
    return sortie


def comparer(avant: Path, apres: Path) -> str:
    """Tableau markdown avant / après (justesse et coût moyen par catégorie)."""
    a = json.loads(avant.read_text(encoding="utf-8"))["cas"]
    b = json.loads(apres.read_text(encoding="utf-8"))["cas"]
    lignes = ["| Catégorie | Cas | Justesse avant | Justesse après | Coût moyen avant | Coût moyen après |",
              "|---|---:|---:|---:|---:|---:|"]
    ga, gb = par_categorie(a), par_categorie(b)
    for nom in list(ga) + ["TOTAL"]:
        ra, rb = (a, b) if nom == "TOTAL" else (ga[nom], gb.get(nom, []))
        sa, sb = stats(ra), stats(rb)
        lignes.append(
            f"| {nom if nom != 'TOTAL' else '**Total**'} | {sa['n']} | {sa['justesse']:.0%} | {sb['justesse']:.0%}"
            f" | {fmt_cout(sa['cout'])} | {fmt_cout(sb['cout'])} |"
        )
    return "\n".join(lignes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="valide les cas sans appeler le LLM")
    parser.add_argument("--modele", default=os.environ.get("EVAL_MODEL", MODELE_PAR_DEFAUT))
    parser.add_argument("--pause", type=float, default=PAUSE_GEMINI, help="secondes entre deux appels Gemini")
    parser.add_argument("--sans-llm", action="store_true", help="joue les appels d'outils prévus, sans modèle")
    parser.add_argument("--seuil", type=float, help="SEUIL_DISTANCE du RAG pour cette exécution (mode sans LLM)")
    parser.add_argument("--etiquette", default="avant", help="suffixe du fichier de résultats (avant, apres)")
    parser.add_argument("--renoter", metavar="FICHIER", help="refait la notation d'un fichier de résultats existant")
    parser.add_argument("--comparer", nargs=2, metavar=("AVANT", "APRES"), help="tableau markdown avant/après")
    args = parser.parse_args()

    if args.renoter:
        sortie = renoter(Path(args.renoter), args.etiquette)
        afficher_tableau(json.loads(sortie.read_text(encoding="utf-8"))["cas"])
        print(f"\n-> {sortie}")
        return 0

    if args.comparer:
        print(comparer(Path(args.comparer[0]), Path(args.comparer[1])))
        return 0

    url = os.environ.get("DATABASE_URL", DEFAULT_URL)
    cas_et_valeurs, invalides = [], []
    with psycopg.connect(url) as conn:
        for cas in charger_cas():
            try:
                verifier_documents(cas)
                verifier_appel(cas)
                cas_et_valeurs.append((cas, valeurs_attendues(conn, cas)))
            except Exception as e:
                conn.rollback()
                invalides.append((cas["id"], str(e).splitlines()[0]))
    if invalides:
        print("Cas invalides :")
        for id_, raison in invalides:
            print(f"  - {id_} : {raison}")
        return 1

    if args.dry_run:
        for cas, valeurs in cas_et_valeurs:
            outil = cas["outil_attendu"]
            outil = "+".join(outil) if isinstance(outil, list) else (outil or "aucun")
            print(f"{cas['id']} [{cas['categorie']}] outil={outil}")
            print(f"    {cas['question']}")
            print(f"    attendu : {valeurs or cas.get('doit_contenir') or cas.get('mots_cles', [])[:3]}")
        print("\nCas par catégorie :")
        for nom, rs in par_categorie([c for c, _ in cas_et_valeurs]).items():
            print(f"  {nom:<16}{len(rs)}")
        print(f"  {'TOTAL':<16}{len(cas_et_valeurs)}\n\n{len(cas_et_valeurs)} cas valides (aucun appel LLM).")
        return 0

    if args.sans_llm:
        resultats = asyncio.run(jouer_sans_llm(cas_et_valeurs, url, args.seuil))
        RESULTATS.mkdir(exist_ok=True)
        sortie = RESULTATS / f"{date.today().isoformat()}-{args.etiquette}-sans-llm.json"
        sortie.write_text(
            json.dumps({"date": date.today().isoformat(), "modele": None, "mode": "sans-llm",
                        "seuil": args.seuil, "etiquette": args.etiquette, "cas": resultats},
                       ensure_ascii=False, indent=2), encoding="utf-8")
        for r in resultats:
            print(f"{'OK  ' if r['juste'] else 'RATE'} {r['id']}  (outils : {', '.join(r['outils_appeles'])})")
        afficher_tableau(resultats)
        ratés = [r for r in resultats if not r["juste"]]
        ignores = len(cas_et_valeurs) - len(resultats)
        print(f"\nScore des outils : {len(resultats) - len(ratés)}/{len(resultats)}"
              f" ({ignores} cas ignorés : pas d'appel d'outil)  -> {sortie}")
        for r in ratés:
            print(f"\n--- {r['id']} : {r['question']}")
            for e in r["echecs"]:
                print(f"  * {e}")
            print(f"  sortie : {r['reponse'].strip()[:300] or '(vide)'}")
        return 1 if ratés else 0

    if est_gemini(args.modele):
        if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
            sys.exit("GEMINI_API_KEY absente (clé gratuite : https://aistudio.google.com/apikey).")
    elif not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY absente (ou utiliser --dry-run ou --sans-llm, sans modèle).")

    resultats = asyncio.run(jouer(cas_et_valeurs, args.modele, url, args.pause))
    RESULTATS.mkdir(exist_ok=True)
    sortie = RESULTATS / f"{date.today().isoformat()}-{args.etiquette}.json"
    sortie.write_text(
        json.dumps({"date": date.today().isoformat(), "modele": args.modele, "etiquette": args.etiquette,
                    "cas": resultats}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    for r in resultats:
        print(f"{'OK  ' if r['juste'] else 'RATE'} {r['id']}  (outils : {', '.join(r['outils_appeles']) or 'aucun'})")
    afficher_tableau(resultats)
    ratés = [r for r in resultats if not r["juste"]]
    print(f"\nScore : {len(resultats) - len(ratés)}/{len(resultats)}  (modèle {args.modele})  -> {sortie}")
    for r in ratés:
        print(f"\n--- {r['id']} : {r['question']}")
        for e in r["echecs"]:
            print(f"  * {e}")
        print(f"  réponse : {r['reponse'].strip()[:300] or '(vide)'}")
    return 1 if ratés else 0


if __name__ == "__main__":
    sys.exit(main())
