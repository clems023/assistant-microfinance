# Assistant IA microfinance

Assistant IA connecte a des donnees de microfinance via un serveur MCP, avec permissions par role et journal d'audit.

## Commandes
- Demarrer la base : `docker compose up -d`
- Reinitialiser la base (efface tout) : `docker compose down -v && docker compose up -d`
- Installer : `python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`
- Generer les donnees : `python data/generate.py` (ajouter `--dry-run` pour tester sans base)
- Acceder a la base : `docker exec -it microfinance-db psql -U microfinance`
- Service d'embeddings (RAG) : `docker compose up -d --build embeddings` (1er lancement : build + modele multilingual-e5-large ~2 Go, plusieurs minutes) ; ingestion des politiques : `python data/embed_policies.py [--dry-run]` (decoupe `docs/politiques/*.md`, remplit `policy_chunks`, idempotent)
- Serveur MCP (stdio) : `MCP_USER_ID=3 python mcp_server/server.py` (ids : 1-2 agent_terrain, 3 responsable, 4 auditeur ; base sur le port 5433, surchargeable via `DATABASE_URL`) ; outils : `rechercher_client` (nom -> client + numeros/statuts de ses 3 derniers prets), `statut_pret` (detail d'un pret par numero), `prets_en_retard` (total + 10 plus anciens), `rechercher_politique` (3 passages max, 400 car., seuil de distance cosinus `SEUIL_DISTANCE`, 0.16 par defaut), `journal_audit` (auditeur seul)
- Demo des roles (via MCP, base de dev) : `python scripts/demo_roles.py` ; captures pour le README : `pip install -r requirements-dev.txt && python scripts/make_screenshots.py`
- Evals de l'assistant (40 cas dans `evals/cases.json` : 14 portefeuille, 10 politique, 6 combine, 5 sans_reponse, 5 hors_perimetre ; base de dev, role responsable) : `python evals/run_evals.py --dry-run` valide les cas sans LLM (reponses attendues calculees par SQL ou verifiees dans `docs/politiques/`) ; `pip install -r requirements-dev.txt && ANTHROPIC_API_KEY=... python evals/run_evals.py --etiquette avant|apres` ecrit `evals/results/<date>-<etiquette>.json` (outil, reponse, justesse, tokens, cout, temps par cas) et affiche un tableau par categorie ; `python evals/run_evals.py --comparer <avant.json> <apres.json>` produit le tableau markdown avant/apres (`--modele` pour changer de modele ; **Gemini (offre gratuite)** : `GEMINI_API_KEY=... python evals/run_evals.py --etiquette avant --modele gemini-2.5-flash` (nom du modele a verifier avec la cle ; requetes espacees par `--pause`, 4 s, reprise sur 429 ; cout n/a) ; **sans LLM, gratuit** : `python evals/run_evals.py --sans-llm [--seuil 0.16] [--etiquette x]` joue l'`appel` prevu par chaque cas (35 cas, les 5 hors_perimetre sont ignores) et verifie la sortie des outils (mesure les outils et le RAG, pas le choix d'outil ni la redaction) ; ecrit `evals/results/<date>-<etiquette>-sans-llm.json` (docker compose up -d requis, dont `embeddings`)
- Tests : `source .venv/bin/activate && python -m pytest` (la base Docker doit tourner sur le port 5433 ; les tests creent puis suppriment une base `microfinance_test`, la base de dev n'est pas touchee)

## Regles du projet
- Donnees 100 % synthetiques, jamais de donnees reelles d'un employeur ou d'un client
- Montants en francs CFA (XOF), stockes en entiers
- Serveur MCP : peu d'outils, descriptions claires, reponses courtes
- Chaque appel d'outil est enregistre dans `audit_log`
- Les permissions par role (agent_terrain, responsable, auditeur) sont verifiees cote serveur, jamais dans le prompt (matrice `PERMISSIONS` dans `mcp_server/server.py`)

## Pieges
- Mesure Gemini (gemini-2.5-flash gratuit, 2026-12-09) : avant 38/40, apres 37/40, ecart dans le bruit ; seul l'ajout du detail par statut dans `prets_en_retard` est une amelioration nette. Resultats dans `evals/results/` (`avant-brut` = premiere execution, notation d'origine, 33/40 dont 2 erreurs 503). `--renoter <fichier>` refait la notation d'un fichier sans rappeler le modele
- La notation par mots-cles est fragile (« je n'ai pas trouve », « je ne peux donc pas » refuses a tort) : ne pas la reajuster a chaque execution, preferer plusieurs executions ou un modele juge
- Gemini (offre gratuite) renvoie parfois 503/429 : `--pause` et les reprises sont dans `run_evals.py`. Le SDK `mcp` 2.x nomme `input_schema` (1.x : `inputSchema`). Ne jamais ecrire de cle API dans un fichier du depot (la cle se passe par variable d'environnement)
- La consigne « refuse les actions sans appeler d'outil » (SYSTEME dans `run_evals.py`) fait parfois reciter la regle au modele
- Mesure sans LLM (35 cas, 2026-12-09) selon `SEUIL_DISTANCE` : 0.14 -> 32/35, 0.15 et 0.16 (defaut) -> 33/35, 0.17 -> 31/35 (l'assurance deces et le teletravail remontent des passages voisins). Le cas `sans-reponse-05-credit-immobilier` echoue a tous les seuils (sujet voisin, absent des documents) et `portefeuille-14` aussi (`prets_en_retard` ne donne pas le nombre de prets en defaut). Seuil sur 10 questions : risque de sur-ajustement, a confirmer avec le modele
- La comparaison d'un entier dans les reponses se fait en nombre entier (13 n'est pas dans #133) ; les `mots_cles` trop larges (« aucun ») donnent de faux positifs, d'ou `mots_cles_outil`
- Le RAG exige le service `embeddings` (Docker) : sans lui, `rechercher_politique` repond « Recherche indisponible ». Le modele e5 n'est pas installable en local sur cette machine (Mac Intel, Python 3.15 : pas de wheel torch/onnxruntime, Homebrew sans binaires) d'ou le conteneur Python 3.12
- Les vecteurs e5 sont tres rapproches (pertinent 0.10-0.16, hors-sujet > 0.19) : le seuil `SEUIL_DISTANCE` doit se regler avec les evals, et ne separe pas un sujet voisin mais absent des documents (c'est au modele de conclure)
- Les `doit_contenir` des cas de politique sont verifies contre `docs/politiques/` par `--dry-run` : si un document change, relancer `embed_policies.py` ET `--dry-run`
- Prets « en_cours » sans echeance impayee dans les donnees synthetiques (ex. pret 30) : choisir les cas d'eval avec une requete SQL, pas au hasard
- `db/schema.sql` n'est applique qu'a la premiere creation du volume Docker : apres une modification du schema, utiliser la commande de reinitialisation
- La dimension de `policy_chunks.embedding` (1024) doit correspondre au modele d'embeddings choisi
