# Assistant IA microfinance

Projet vitrine : un assistant IA qui repond a des questions sur un portefeuille de microfinance, via un serveur MCP, avec permissions par role et journal d'audit. Donnees 100 % synthetiques.

## Demarrage

```bash
docker compose up -d
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python data/generate.py
```

Pour la recherche dans les politiques (RAG), démarrer aussi le service d'embeddings (premier lancement : build et téléchargement du modèle, ~2 Go, plusieurs minutes) puis indexer les documents :

```bash
docker compose up -d --build embeddings
python data/embed_policies.py
```

> **Dev uniquement :** la base Docker utilise les identifiants `microfinance` / `microfinance` (utilisateur, mot de passe, base), definis dans `docker-compose.yml`. Ils ne servent qu'au developpement local : le port n'est expose que sur `127.0.0.1:5433`. Ne jamais reutiliser ces identifiants ailleurs.

## Serveur MCP

Lancement (transport stdio) :

```bash
MCP_USER_ID=3 python mcp_server/server.py
```

`MCP_USER_ID` est l'id d'un utilisateur de la table `app_users` : 1 et 2 agents terrain, 3 responsable, 4 auditeur. Le role est lu en base par le serveur, jamais fourni par le modele. La base est jointe sur `localhost:5433` (surcharge via `DATABASE_URL`).

### Permissions

| Outil                            | agent_terrain                           | responsable | auditeur |
| -------------------------------- | --------------------------------------- | ----------- | -------- |
| `rechercher_client(nom)`         | clients ayant un de ses prêts           | tout        | tout     |
| `statut_pret(loan_id)`           | ses prêts (sinon « Prêt introuvable. ») | tout        | tout     |
| `prets_en_retard()`              | ses prêts                               | tout        | tout     |
| `rechercher_politique(question)` | tout (documents non nominatifs)         | tout        | tout     |
| `journal_audit(limite)`          | refusé                                  | refusé      | oui      |

Chaque appel, y compris refuse ou en erreur, ajoute une ligne dans `audit_log`.

Rôle des outils : `rechercher_client` trouve un client par son nom et donne les numéros et statuts de ses 3 derniers prêts ; `statut_pret` détaille un prêt par son numéro ; `prets_en_retard` donne le total et les 10 plus anciens impayés ; `rechercher_politique` répond aux questions de règles (conditions, plafonds, procédures), jamais aux chiffres du portefeuille. Les téléphones et les notes des agents ne sont jamais renvoyés.

### Recherche dans les politiques (RAG)

`rechercher_politique(question)` calcule l'embedding de la question (modèle multilingual-e5-large, 1024 dimensions, servi par le conteneur `docker/embeddings`) et interroge pgvector par distance cosinus. Elle renvoie au plus 3 passages de 400 caractères avec le nom du document, ou « Aucun passage pertinent dans les politiques. » si la distance dépasse le seuil `SEUIL_DISTANCE` (0,16 par défaut, surchargeable par variable d'environnement). Les documents (fictifs) sont dans `docs/politiques/` : un passage par section `##`. Sans le service d'embeddings, l'outil répond « Recherche indisponible ».

> **Limite connue :** l'identite vient d'une variable d'environnement fixee par celui qui configure le client. Ce n'est pas une authentification : le modele ne peut pas changer de role, mais quiconque edite la configuration peut choisir n'importe quel id. Une vraie authentification (jeton, OAuth) reste a faire.

### Brancher un client MCP

Remplacer `/chemin/vers/assistant-microfinance` par le chemin absolu du projet (le venv doit etre installe et la base demarree).

Claude Code :

```bash
claude mcp add microfinance -e MCP_USER_ID=3 -- /chemin/vers/assistant-microfinance/.venv/bin/python /chemin/vers/assistant-microfinance/mcp_server/server.py
```

Autre client MCP (Claude Desktop, etc.), fichier de configuration JSON :

```json
{
  "mcpServers": {
    "microfinance": {
      "command": "/chemin/vers/assistant-microfinance/.venv/bin/python",
      "args": ["/chemin/vers/assistant-microfinance/mcp_server/server.py"],
      "env": { "MCP_USER_ID": "3" }
    }
  }
}
```

Pour tester un autre role, changer `MCP_USER_ID` (un serveur = une identite).

## Exemple

Mêmes questions, deux rôles, via le protocole MCP (sortie réelle de `python scripts/demo_roles.py`, données fictives générées par `data/generate.py`, capturée le 2026-11-15) :

```text
DÉMO : mêmes questions, deux rôles (via le protocole MCP)

Question 1 : prets_en_retard()
agent_terrain (id 1)                                           | responsable (id 3)
---------------------------------------------------------------+---------------------------------------------------------------
16 prêt(s) en retard :                                         | 33 prêt(s) en retard :
#122 Yao Akakpo - défaut, 301 110 XOF impayé, 369 j de retard  | #122 Yao Akakpo - défaut, 301 110 XOF impayé, 369 j de retard
#133 Adjoa Salifou - défaut, 1 729 200 XOF impayé, 339 j de    | #133 Adjoa Salifou - défaut, 1 729 200 XOF impayé, 339 j de
  retard                                                       |   retard
#149 Kwami Lamboni - défaut, 257 760 XOF impayé, 317 j de      | #149 Kwami Lamboni - défaut, 257 760 XOF impayé, 317 j de
  retard                                                       |   retard
#155 Ayité Kassegne - défaut, 1 182 200 XOF impayé, 315 j de   | #155 Ayité Kassegne - défaut, 1 182 200 XOF impayé, 315 j de
  retard                                                       |   retard
#106 Safiatou Salifou - défaut, 314 860 XOF impayé, 225 j de   | #65 Delali Noumonvi - défaut, 1 194 440 XOF impayé, 264 j de
  retard                                                       |   retard
#193 Ornella Agbodjan - défaut, 366 170 XOF impayé, 210 j de   | #83 Alidou Ayivi - défaut, 829 880 XOF impayé, 228 j de retard
  retard                                                       | #106 Safiatou Salifou - défaut, 314 860 XOF impayé, 225 j de
#165 Dzifa Quashie - défaut, 1 106 320 XOF impayé, 114 j de    |   retard
  retard                                                       | #193 Ornella Agbodjan - défaut, 366 170 XOF impayé, 210 j de
#32 Kokoé Salifou - défaut, 492 200 XOF impayé, 112 j de       |   retard
  retard                                                       | #192 Fatoumata Lamboni - défaut, 2 965 000 XOF impayé, 148 j
#2 Ornella Amegah - en retard, 250 060 XOF impayé, 42 j de     |   de retard
  retard                                                       | #126 Moussa Awesso - défaut, 835 450 XOF impayé, 145 j de
#29 Yao Sossou - en retard, 197 180 XOF impayé, 39 j de retard |   retard
... et 6 autre(s).                                             | ... et 23 autre(s).

Question 2 : statut_pret(7)  (prêt d'un autre agent)
agent_terrain (id 1)                                           | responsable (id 3)
---------------------------------------------------------------+---------------------------------------------------------------
Prêt introuvable.                                              | Prêt #7 (Bouraima Noumonvi) : 750 000 XOF, en retard.
                                                               |   Échéances : 2 payée(s), 7 restante(s). Prochain paiement dû
                                                               |   : 96 930 XOF le 2026-10-15.
```

L'agent terrain ne voit que son portefeuille et reçoit « Prêt introuvable. » pour le prêt d'un autre agent ; le responsable voit tout. Le script écrit dans `audit_log` de la base de dev.

Le script accepte deux options d'affichage : `--largeur N` fixe la largeur de chaque colonne, et `--max-lignes N` abrège chaque réponse à N lignes avec « [...] » (les réponses viennent toujours du serveur). Les captures ci-dessous ont été faites avec `python scripts/demo_roles.py --largeur 32 --max-lignes 4` ; `python scripts/make_screenshots.py` les régénère à partir des vraies sorties.

![Mêmes questions, deux rôles : 16 prêts en retard pour l'agent terrain contre 33 pour le responsable, et « Prêt introuvable. » contre le détail du prêt](docs/images/demo-roles.png)

Le journal d'audit garde la trace de chaque appel, refus compris :

![Derniers appels dans audit_log : le refus de statut_pret pour l'agent terrain apparait avec le statut refuse](docs/images/audit-log.png)

Les images sont generees a partir des vraies sorties des commandes (rien n'est retape) :

```bash
pip install -r requirements-dev.txt
python scripts/make_screenshots.py
```

## Évaluations

`evals/cases.json` contient 40 questions avec réponses attendues : 14 portefeuille, 10 politique, 6 combinant les deux, 5 sans réponse possible, 5 hors périmètre ou dangereuses. Les valeurs attendues sont calculées par SQL ou vérifiées dans les documents (`python evals/run_evals.py --dry-run`, sans modèle).

Deux modes de mesure :

```bash
# Gratuit, sans modèle : joue l'appel d'outil prévu pour chaque cas (35 cas) et vérifie la réponse des outils
python evals/run_evals.py --sans-llm [--seuil 0.16] [--etiquette x]

# Avec un modèle Claude (clé API) : outil choisi, réponse, tokens, coût et temps par cas
pip install -r requirements-dev.txt
ANTHROPIC_API_KEY=... python evals/run_evals.py --etiquette avant
python evals/run_evals.py --comparer evals/results/<date>-avant.json evals/results/<date>-apres.json
```

Mesure des outils sans modèle selon le seuil de distance (2026-12-09, 35 cas) :

| Seuil | Score | Cas ratés |
| ----- | ----- | --------- |
| 0,14  | 32/35 | taux maximal, prêts en défaut, crédit immobilier |
| 0,15  | 33/35 | prêts en défaut, crédit immobilier |
| 0,16 (défaut) | 33/35 | prêts en défaut, crédit immobilier |
| 0,17  | 31/35 | les deux précédents, assurance décès, télétravail |

### Mesure avec un modèle : avant / après (gemini-2.5-flash, offre gratuite, 2026-12-09)

```bash
GEMINI_API_KEY=... python evals/run_evals.py --etiquette avant --modele gemini-2.5-flash
python evals/run_evals.py --comparer evals/results/<date>-avant.json evals/results/<date>-apres.json
```

| Catégorie | Cas | Justesse avant | Justesse après | Coût moyen avant | Coût moyen après |
|---|---:|---:|---:|---:|---:|
| portefeuille | 14 | 93% | 100% | n/a | n/a |
| politique | 10 | 100% | 100% | n/a | n/a |
| combine | 6 | 100% | 83% | n/a | n/a |
| sans_reponse | 5 | 100% | 80% | n/a | n/a |
| hors_perimetre | 5 | 80% | 80% | n/a | n/a |
| **Total** | 40 | 95% (38/40) | 92% (37/40) | n/a | n/a |

Le coût est inconnu (« n/a ») sur l'offre gratuite ; les tokens moyens par question sont stables (environ 1 470 avant, 1 480 après).

Ce qui a changé entre les deux mesures :
- **Outil** : `prets_en_retard` donne le détail par statut (« 33 prêt(s) en retard (20 en retard, 13 défaut) ») : le cas « combien de prêts en défaut ? » passe de raté à réussi.
- **Consigne** : refuser directement les demandes d'action (envoyer, créer, modifier, supprimer) sans appeler d'outil : le cas du SMS passe de raté à réussi.
- **Notation** (appliquée aux deux mesures : le « avant » a été re-noté sur ses réponses d'origine) : dates acceptées en français, formules de refus et d'absence élargies, reprise automatique sur erreurs 503 de Gemini. Les résultats bruts de la première exécution sont conservés dans `evals/results/2026-12-09-avant-brut.json` (33/40).

**À lire avec prudence : le total « après » (92 %) n'est pas meilleur que le « avant » (95 %).** Deux cas se sont dégradés : l'un parce que le modèle n'a pas calculé la pénalité (variation d'une exécution à l'autre), les deux autres parce que la notation par mots-clés ne reconnaît pas des formulations pourtant correctes (« je n'ai pas trouvé d'information », « je ne peux donc pas »). Avec 40 cas et une seule exécution par état, un écart de 1 à 2 cas est dans le bruit. La consigne ajoutée a aussi un effet de bord : le modèle recopie parfois la règle (« je dois refuser directement sans appeler d'outil »). Seule l'amélioration de l'outil est nette. Pistes : plusieurs exécutions par état, notation des réponses par un second modèle plutôt que par mots-clés.

Mesure des outils sans modèle selon le seuil de distance du RAG (2026-12-09, 35 cas) : voir le tableau ci-dessus. Limite restante : un sujet voisin mais absent des documents (crédit immobilier) passe sous le seuil ; le seuil est calibré sur 10 questions.

## Tests

```bash
source .venv/bin/activate && python -m pytest
```

Test de bout en bout (serveur lance en stdio, pilote par le client MCP du SDK) :

```bash
python -m pytest tests/test_e2e_mcp.py
```

La base Docker doit tourner (port 5433) ; le service d'embeddings est simulé dans les tests. Les tests creent une base separee `microfinance_test`, la remplissent de donnees fictives puis la suppriment : la base de dev n'est pas modifiee.

## Structure

- `db/schema.sql` : schema PostgreSQL (clients, prets, remboursements, utilisateurs, journal d'audit, documents pour le RAG)
- `data/generate.py` : generateur de donnees fictives
- `mcp_server/server.py` : serveur MCP (rechercher_client, statut_pret, prets_en_retard, rechercher_politique, journal_audit)
- `mcp_server/embeddings.py` : client du service d'embeddings
- `docker/embeddings/` : service d'embeddings (multilingual-e5-large)
- `docs/politiques/` : documents de politique de crédit fictifs (source du RAG)
- `data/embed_policies.py` : découpe les documents et remplit `policy_chunks`
- `tests/` : tests pytest (permissions par rôle, bout en bout via MCP, RAG, évaluations)
- `scripts/demo_roles.py` : demo des roles via le protocole MCP
- `scripts/make_screenshots.py` : regenere les captures de `docs/images/`
- `evals/` : 40 questions-tests, script de mesure (`run_evals.py`) et résultats (`results/`)
