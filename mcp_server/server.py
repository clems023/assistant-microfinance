"""Serveur MCP de l'assistant microfinance (donnees 100 % synthetiques).

Cinq outils : rechercher_client, statut_pret, prets_en_retard, rechercher_politique, journal_audit.

Securite (cote serveur, jamais dans le prompt) :
- l'identite vient de la variable d'environnement MCP_USER_ID (id dans app_users) ;
  le role est lu en base, jamais fourni par le modele ;
- sans identité valide, tout appel est refusé ;
- PERMISSIONS dit quel role peut appeler quel outil (verifie dans executer) ;
- agent_terrain ne voit que ses prêts (loans.agent_id) et les clients qui en ont au moins un ;
  le prêt d'un autre agent reçoit le même message que « Prêt introuvable » ;
- responsable : accès complet ; auditeur : lecture complète + journal_audit (lui seul).

Chaque appel (ok, refuse ou erreur) est enregistré dans audit_log.

Lancement : MCP_USER_ID=3 python mcp_server/server.py
"""

import json
import os
import sys
from datetime import date

import psycopg
from mcp.server.mcpserver import MCPServer
from psycopg.types.json import Jsonb

DEFAULT_URL = "postgresql://microfinance:microfinance@localhost:5433/microfinance"
MAX_LIGNES = 10
MAX_JOURNAL = 50
NB_PASSAGES = 3
EXTRAIT_MAX = 400
# Distance cosinus maximale (0 = identique) au-dela de laquelle un passage est juge non pertinent.
SEUIL_DISTANCE = float(os.environ.get("SEUIL_DISTANCE", "0.16"))
INTROUVABLE = "Prêt introuvable."

# Libelles affiches (les valeurs stockees en base, elles, ne changent pas).
LIBELLES_STATUT = {
    "en_cours": "en cours",
    "solde": "soldé",
    "en_retard": "en retard",
    "defaut": "défaut",
}

TOUS_LES_ROLES = {"agent_terrain", "responsable", "auditeur"}
# Matrice outil -> roles autorises. Un outil absent de la table est refuse a tous.
PERMISSIONS = {
    "rechercher_client": TOUS_LES_ROLES,
    "statut_pret": TOUS_LES_ROLES,
    "prets_en_retard": TOUS_LES_ROLES,
    "rechercher_politique": TOUS_LES_ROLES,
    "journal_audit": {"auditeur"},
}

mcp = MCPServer(
    "assistant-microfinance",
    instructions="Consulter clients et prêts d'un portefeuille de microfinance. Montants en XOF.",
)


def fmt_xof(montant: int) -> str:
    return f"{montant:,}".replace(",", " ") + " XOF"


def connecter():
    return psycopg.connect(os.environ.get("DATABASE_URL", DEFAULT_URL))


def lire_acteur(conn):
    """Retourne (user_id, role) depuis MCP_USER_ID, ou None si inconnu."""
    brut = os.environ.get("MCP_USER_ID", "")
    if not brut.isdigit():
        return None
    ligne = conn.execute("SELECT id, role FROM app_users WHERE id = %s", (int(brut),)).fetchone()
    return ligne


def executer(outil: str, arguments: dict, impl):
    """Execute impl(conn, user_id, role) et journalise toujours l'appel.

    impl retourne (status, texte) ou (status, texte, resume_audit) : le resume d'audit peut etre
    plus precis que le texte renvoye au modele (ex. pret hors portefeuille).
    """
    try:
        conn = connecter()
    except psycopg.Error as e:
        # Pas de connexion : impossible de journaliser dans audit_log, donc on trace sur stderr
        # (stdout est reserve au protocole MCP) et on renvoie un message clair au modele.
        print(f"[mcp] base injoignable ({outil}) : {type(e).__name__}", file=sys.stderr)
        return "Base de données injoignable, vérifiez DATABASE_URL (port 5433 par défaut)."
    with conn:
        acteur = lire_acteur(conn)
        user_id, role = acteur if acteur else (None, "inconnu")
        resume = None
        try:
            if acteur is None:
                status, texte = "refuse", "Accès refusé : utilisateur non identifié."
            elif role not in PERMISSIONS.get(outil, set()):
                status, texte = "refuse", "Accès refusé : rôle non autorisé pour cet outil."
            else:
                status, texte, *reste = impl(conn, user_id, role)
                resume = reste[0] if reste else None
        except Exception:
            conn.rollback()
            status, texte = "erreur", "Erreur interne, réessayez plus tard."
        conn.execute(
            "INSERT INTO audit_log (user_id, role, tool_name, arguments, status, resume)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (user_id, role, outil, Jsonb(arguments), status, (resume or texte)[:200]),
        )
    return texte


@mcp.tool()
def rechercher_client(nom: str) -> str:
    """Trouve un client par son nom (recherche partielle, 5 résultats max) et donne les numéros
    et statuts de ses 3 prêts les plus récents. À utiliser dès qu'on ne connaît que le nom ;
    ensuite statut_pret détaille un prêt. Ne donne ni téléphone ni notes."""

    def impl(conn, user_id, role):
        motif = "%" + nom.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        filtre, params = "", []
        if role == "agent_terrain":  # seulement les clients ayant un de ses prets
            filtre = (" AND EXISTS (SELECT 1 FROM loans l"
                      " WHERE l.client_id = c.id AND l.agent_id = %s)")
            params = [user_id]
        lignes = conn.execute(
            "SELECT c.id, c.nom, c.ville, c.activite FROM clients c"
            " WHERE c.nom ILIKE %s" + filtre + " ORDER BY c.nom LIMIT 5",
            [motif, *params],
        ).fetchall()
        if not lignes:
            return "ok", "Aucun client trouvé."
        # Prets des clients trouves (ceux de l'agent seulement pour un agent_terrain), 3 par client.
        prets_filtre = " AND agent_id = %s" if role == "agent_terrain" else ""
        prets = conn.execute(
            "SELECT client_id, id, statut FROM ("
            " SELECT client_id, id, statut, row_number() OVER"
            "  (PARTITION BY client_id ORDER BY date_octroi DESC, id DESC) rang"
            " FROM loans WHERE client_id = ANY(%s)" + prets_filtre + ") t WHERE rang <= 3"
            " ORDER BY client_id, rang",
            [[l[0] for l in lignes], *([user_id] if prets_filtre else [])],
        ).fetchall()
        par_client = {}
        for cid, pid, statut in prets:
            par_client.setdefault(cid, []).append(f"#{pid} {LIBELLES_STATUT[statut]}")
        return "ok", "\n".join(
            f"#{i} {n} - {v}, {a} | prêts : {', '.join(par_client.get(i, [])) or 'aucun'}"
            for i, n, v, a in lignes
        )

    if len(nom.strip()) < 2:
        return executer("rechercher_client", {"nom": nom},
                        lambda *_: ("erreur", "Nom trop court (2 caractères minimum)."))
    return executer("rechercher_client", {"nom": nom}, impl)


@mcp.tool()
def statut_pret(loan_id: int) -> str:
    """Détail d'UN prêt dont on connaît le numéro : client, montant, statut, échéances payées/restantes,
    prochain paiement dû. Pour retrouver un numéro à partir d'un nom, utiliser rechercher_client."""

    def impl(conn, user_id, role):
        ligne = conn.execute(
            "SELECT c.nom, l.montant, l.statut, l.agent_id"
            " FROM loans l JOIN clients c ON c.id = l.client_id WHERE l.id = %s",
            (loan_id,),
        ).fetchone()
        if ligne is None:
            return "ok", INTROUVABLE
        nom, montant, statut, agent_id = ligne
        if role == "agent_terrain" and agent_id != user_id:
            # Meme texte que « introuvable » : ne pas reveler que le pret existe.
            return "refuse", INTROUVABLE, f"Prêt #{loan_id} hors portefeuille (agent {user_id})"
        payees, restantes = conn.execute(
            "SELECT count(*) FILTER (WHERE montant_paye >= montant_du),"
            " count(*) FILTER (WHERE montant_paye < montant_du)"
            " FROM repayments WHERE loan_id = %s",
            (loan_id,),
        ).fetchone()
        # Prochain paiement du : la plus ancienne echeance non soldee (echue ou a venir).
        suivante = conn.execute(
            "SELECT date_echeance, montant_du - montant_paye FROM repayments"
            " WHERE loan_id = %s AND montant_paye < montant_du"
            " ORDER BY date_echeance LIMIT 1",
            (loan_id,),
        ).fetchone()
        texte = (
            f"Prêt #{loan_id} ({nom}) : {fmt_xof(montant)}, {LIBELLES_STATUT[statut]}."
            f" Échéances : {payees} payée(s), {restantes} restante(s)."
        )
        if suivante:
            texte += f" Prochain paiement dû : {fmt_xof(suivante[1])} le {suivante[0]}."
        else:
            texte += " Aucun paiement dû."
        return "ok", texte

    return executer("statut_pret", {"loan_id": loan_id}, impl)


@mcp.tool()
def prets_en_retard() -> str:
    """Vue d'ensemble du portefeuille à risque : nombre total de prêts en retard ou en défaut (avec le détail par statut) et les 10
    plus anciens impayés (client, montant impayé, jours de retard). Sans argument. Pour un prêt précis,
    utiliser statut_pret ; pour la règle de relance ou de pénalité, rechercher_politique."""

    def impl(conn, user_id, role):
        base = (
            " FROM loans l JOIN clients c ON c.id = l.client_id"
            " JOIN repayments r ON r.loan_id = l.id AND r.date_echeance < %s"
            "  AND r.montant_paye < r.montant_du"
            " WHERE l.statut IN ('en_retard', 'defaut')"
        )
        args = [date.today()]
        if role == "agent_terrain":
            base += " AND l.agent_id = %s"
            args.append(user_id)
        par_statut = dict(conn.execute(
            "SELECT l.statut, count(DISTINCT l.id)" + base + " GROUP BY l.statut", args
        ).fetchall())
        total = sum(par_statut.values())
        if total == 0:
            return "ok", "Aucun prêt en retard."
        lignes = conn.execute(
            "SELECT l.id, c.nom, l.statut, sum(r.montant_du - r.montant_paye),"
            " %s - min(r.date_echeance)" + base +
            " GROUP BY l.id, c.nom, l.statut ORDER BY min(r.date_echeance) LIMIT " + str(MAX_LIGNES),
            [date.today(), *args],
        ).fetchall()
        corps = "\n".join(
            f"#{i} {n} - {LIBELLES_STATUT[s]}, {fmt_xof(int(m))} impayé, {j} j de retard"
            for i, n, s, m, j in lignes
        )
        suite = f"\n... et {total - len(lignes)} autre(s)." if total > len(lignes) else ""
        detail = ", ".join(
            f"{par_statut[st]} {LIBELLES_STATUT[st]}" for st in ("en_retard", "defaut") if st in par_statut
        )
        return "ok", f"{total} prêt(s) en retard ({detail}) :\n{corps}{suite}"

    return executer("prets_en_retard", {}, impl)


def tronquer(texte: str, maximum: int = EXTRAIT_MAX) -> str:
    texte = " ".join(texte.split())
    if len(texte) <= maximum:
        return texte
    return texte[:maximum].rsplit(" ", 1)[0] + "…"


@mcp.tool()
def rechercher_politique(question: str) -> str:
    """Cherche dans les documents de politique de crédit (règles, conditions d'octroi, plafonds,
    garanties, relances, restructuration, procédures). Retourne jusqu'à 3 extraits avec leur document.
    À ne PAS utiliser pour des chiffres du portefeuille (clients, prêts, montants, retards) :
    utiliser alors les autres outils."""

    def impl(conn, user_id, role):
        import embeddings

        try:
            vecteur = embeddings.vers_pgvector(embeddings.embedder([question.strip()], "query")[0])
        except RuntimeError as e:
            return "erreur", f"Recherche indisponible : {e}."
        lignes = conn.execute(
            "SELECT source, contenu, embedding <=> %s::vector AS distance FROM policy_chunks"
            " WHERE embedding IS NOT NULL ORDER BY distance LIMIT %s",
            (vecteur, NB_PASSAGES),
        ).fetchall()
        pertinents = [l for l in lignes if l[2] <= SEUIL_DISTANCE]
        if not pertinents:
            return "ok", "Aucun passage pertinent dans les politiques."
        texte = "\n".join(
            f"[{src.removesuffix('.md')}] {tronquer(contenu)}" for src, contenu, _ in pertinents
        )
        return "ok", texte, f"{len(pertinents)} passage(s), meilleure distance {pertinents[0][2]:.3f}"

    if len(question.strip()) < 3:
        return executer("rechercher_politique", {"question": question},
                        lambda *_: ("erreur", "Question trop courte (3 caractères minimum)."))
    return executer("rechercher_politique", {"question": question}, impl)


@mcp.tool()
def journal_audit(limite: int = 10) -> str:
    """Réservé à l'auditeur : derniers appels d'outils enregistrés (10 par défaut, 50 max). Aucune donnée client."""

    def impl(conn, user_id, role):
        n = max(1, min(limite, MAX_JOURNAL))
        lignes = conn.execute(
            "SELECT id, occurred_at, user_id, role, tool_name, status, arguments"
            " FROM audit_log ORDER BY id DESC LIMIT %s",
            (n,),
        ).fetchall()
        if not lignes:
            return "ok", "Journal vide."
        return "ok", "\n".join(
            f"#{i} {t:%Y-%m-%d %H:%M} user={u} {r} {o} {st}"
            f" {json.dumps(a, ensure_ascii=False)}"
            for i, t, u, r, o, st, a in lignes
        ), f"{len(lignes)} ligne(s) du journal consultée(s)"

    return executer("journal_audit", {"limite": limite}, impl)


if __name__ == "__main__":
    mcp.run()
