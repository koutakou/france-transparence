"""Vues séparées AGORA reconstruites depuis le JSON intégral de la HATVP.

POURQUOI. `ingest_lobbying` lit les vues séparées CSV que la HATVP dérive
chaque nuit de son JSON intégral. Le 09/12/2026, ce zip a commencé à sortir
sans aucun CSV (9 Ko : la documentation et le README seulement), alors que le
JSON intégral, lui, restait publié et à jour. Une seule source amont cassée
gelait tout le site. Ce module refait la mise à plat à partir du JSON quand le
zip est inutilisable ; `ingest_lobbying.executer` ne l'appelle que dans ce cas.

FIDÉLITÉ. La mise à plat reproduit celle de la HATVP, quirks compris, pour que
`construire` lise exactement ce qu'il lit d'habitude :
- identifiants positionnels (0, 1, 2…) dans l'ordre du JSON, comme les vues
  officielles, qui ne sont pas plus stables d'un jour à l'autre ;
- `reponsablesPublics` (sic) vaut « catégorie - ministère1, ministère2 » :
  coupé sur le premier « - », puis les ministères sur la virgule SANS retirer
  l'espace qui suit (« Environnement » puis «  énergie et mer ») — c'est la
  coupure que `PORTEFEUILLES_MINISTERIELS` recompose ;
- fourchettes : « > = 10 000 euros et < 25 000 euros » devient
  « ≥ 10 000 € et < 25 000 € », bornes « 10000 » et « 25000.0 », « inf »
  pour une fourchette ouverte, « 0 » / « 0.0 » quand rien n'est déclaré ;
- dates d'exercice et de publication en AAAA-MM-JJ, dates de l'entité
  (`datePremierePublication`…) laissées telles quelles (JJ/MM/AAAA hh:mm:ss).
Vérifié le 10/12/2026 contre les vues officielles du 19/08/2026, sur clés
naturelles (identifiant national, période d'exercice, identifiant de fiche) :
sur 112 230 fiches communes, 112 240 blocs d'actions, 24 297 exercices et
4 060 entités, les seuls écarts sont des fiches réellement modifiées entre
les deux dates (0,02 % des blocs d'actions) ; aucun écart systématique. Le
test `test_vues_json_identiques_aux_vues_officielles` rejoue cette preuve sur
la fixture.

Seules les dix vues lues par `ingest_lobbying` sont écrites. Le JSON (~140 Mo)
est lu par blocs de 1 Mio, publication par publication : ~90 Mo de mémoire
résidente mesurés sur le fichier du 10/12/2026, contre 1,9 Go en le chargeant
d'un bloc (et 443 Mo avec des blocs de 4 Mio).

CLÉS RENOMMÉES. La voie CSV échoue bruyamment quand une colonne change de nom
(DuckDB ne la trouve pas). Ici, tout est lu par `.get` : une clé renommée
viderait une colonne sans bruit, et le site publierait par exemple zéro
organisation en défaut sous l'étiquette « liste officielle ». `CLES_EXIGEES`
liste les clés que `construire` consomme : chacune doit apparaître au moins
une fois dans le fichier, sinon l'échec est franc.
"""

from __future__ import annotations

import codecs
import csv
import json
import re
from contextlib import ExitStack
from pathlib import Path
from typing import Iterator

URL_JSON = "https://www.hatvp.fr/agora/opendata/agora_repertoire_opendata.json"

# En-têtes des vues officielles, à l'identique (ordre compris).
ENTETES = {
    "1_informations_generales.csv": (
        "representants_id", "adresse", "code_postal", "dateCessation",
        "derniere_publication_activite", "date_premiere_publication",
        "declaration_organisation_appartenance", "declaration_tiers",
        "denomination", "identifiant_national", "activites_publiees",
        "page_facebook", "page_linkedin", "page_twitter", "site_web",
        "motifDesinscription", "motivationDesinscription", "nom_usage_HATVP",
        "pays", "sigle_HATVP", "type_identifiant_national", "ville",
        "label_categorie_organisation",
        "categorieOrganisation_notifSansChiffreAffaire"),
    "6_niveaux_intervention.csv": ("niveau_intervention", "representants_id"),
    "7_domaines_intervention.csv": (
        "domaines_intervention_actions_menees", "activite_id"),
    "8_objets_activites.csv": (
        "activite_id", "exercices_id", "date_publication_activite",
        "identifiant_fiche", "objet_activite"),
    "9_secteurs_activites.csv": ("secteur_activite", "representants_id"),
    "10_actions_menees.csv": (
        "action_menee", "action_representation_interet_id",
        "action_menee_autre"),
    "12_decisions_concernees.csv": (
        "decision_concernee", "action_representation_interet_id"),
    "13_ministeres_aai_api.csv": (
        "action_representation_interet_id", "responsable_public",
        "departement_ministeriel",
        "responsable_public_ou_dpt_ministeriel_autre"),
    "14_observations.csv": (
        "action_representation_interet_id", "activite_id", "observation"),
    "15_exercices.csv": (
        "exercices_id", "representants_id", "date_debut", "date_fin",
        "exercice_sans_activite", "nombre_activites",
        "publicationCourante_dispenseDeclaration",
        "publicationCourante_activitesRIE", "declaration_incomplete",
        "date_publication", "exercice_sans_CA", "montant_depense",
        "nombre_salaries", "publicationCourante_dateLd",
        "publicationCourante_commentaire", "chiffre_affaires", "annee_debut",
        "annee_fin", "montant_depense_inf", "montant_depense_sup", "ca_inf",
        "ca_sup"),
}


# Clés que les vues lues par `construire` consomment, par niveau du JSON.
# `nomUsageHatvp` et `sigleHatvp` (une entité sur six) n'y sont pas : leur
# absence ne fausse aucun compte, elle vide un nom d'usage.
CLES_EXIGEES = frozenset({
    "publication.denomination", "publication.identifiantNational",
    "publication.typeIdentifiantNational", "publication.categorieOrganisation",
    "publication.ville", "publication.pays", "publication.dateCessation",
    "publication.datePremierePublication",
    "publication.dateDernierePublicationActivite", "publication.activites",
    "publication.exercices", "categorie.label",
    "listes.listNiveauIntervention", "listes.listSecteursActivites",
    "exercice.dateDebut", "exercice.dateFin", "exercice.defautDeclaration",
    "exercice.publicationDate", "exercice.montantDepense",
    "exercice.nombreSalaries", "exercice.chiffreAffaire", "exercice.activites",
    "activite.publicationDate", "activite.identifiantFiche", "activite.objet",
    "activite.domainesIntervention", "activite.actionsRepresentationInteret",
    "action.actionsMenees", "action.decisionsConcernees", "action.observation",
    "action.reponsablesPublics",
})


class JsonAgoraInvalide(RuntimeError):
    """Le JSON intégral n'a pas la forme attendue : échec franc."""


def _texte(v) -> str:
    return "" if v is None else str(v)


def _booleen(v) -> str:
    return "" if v is None else str(bool(v))


def date_iso(v: str | None) -> str:
    """« 29/04/2024 à 16:46:10 » ou « 01-01-2026 » → « 2024-04-29 »."""
    if not v:
        return ""
    m = re.match(r"(\d{2})[/-](\d{2})[/-](\d{4})", v)
    if not m:
        raise JsonAgoraInvalide(f"date inattendue dans le JSON AGORA : {v!r}")
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"


def fourchette(v: str | None) -> tuple[str, str, str]:
    """Libellé JSON → (libellé, borne basse, borne haute) au format des vues."""
    if not v:
        return "", "0", "0.0"
    libelle = v.replace("> =", "≥").replace(" euros", " €")
    nombres = [int(x.replace(" ", "")) for x in re.findall(r"\d[\d ]*\d|\d", v)]
    if v.startswith("<") and len(nombres) == 1:
        return libelle, "0", f"{float(nombres[0])}"
    if v.startswith("> =") and len(nombres) == 1:
        return libelle, str(nombres[0]), "inf"
    if v.startswith("> =") and len(nombres) == 2:
        return libelle, str(nombres[0]), f"{float(nombres[1])}"
    raise JsonAgoraInvalide(f"fourchette inattendue dans le JSON AGORA : {v!r}")


def responsables(valeur: str) -> list[tuple[str, str]]:
    """« catégorie - ministère1, ministère2 » → [(catégorie, ministère), …].

    Coupure de la HATVP : premier « - », puis la virgule, espace conservé.
    """
    categorie, _, precisions = valeur.partition(" - ")
    if not precisions:
        return [(categorie, "")]
    return [(categorie, p) for p in precisions.split(",")]


class _Flux:
    """Texte du fichier décodé par blocs : on n'en garde que la fin utile."""

    def __init__(self, f, taille_bloc: int):
        self.f, self.taille_bloc = f, taille_bloc
        self.decodeur = codecs.getincrementaldecoder("utf-8-sig")()
        self.texte, self.i, self.fini = "", 0, False

    def lire(self) -> bool:
        """Ajoute un bloc ; False quand le fichier est épuisé."""
        if self.fini:
            return False
        bloc = self.f.read(self.taille_bloc)
        if self.i > self.taille_bloc:  # on jette ce qui est déjà lu
            self.texte, self.i = self.texte[self.i:], 0
        self.texte += self.decodeur.decode(bloc, final=not bloc)
        self.fini = not bloc
        return True

    def caractere(self) -> str:
        """Prochain caractère non blanc ('' en fin de fichier), sans l'avancer."""
        while True:
            while self.i < len(self.texte) and self.texte[self.i] in " \t\r\n":
                self.i += 1
            if self.i < len(self.texte) or not self.lire():
                return self.texte[self.i:self.i + 1]


def publications(chemin_json: Path, taille_bloc: int = 1 << 20) -> Iterator[dict]:
    """Les publications du JSON intégral, une à une, lu par blocs.

    Charger le fichier d'un bloc coûte 1,9 Go (arbre Python), et même le seul
    texte 1,3 Go (il contient des caractères hors du plan de base : 4 octets
    par caractère). Lu par blocs de 1 Mio, la mémoire reste à la taille d'un
    bloc et d'une publication (la plus grosse : 2,1 Mo).
    """
    decodeur = json.JSONDecoder()
    with open(chemin_json, "rb") as f:
        flux = _Flux(f, taille_bloc)
        while len(flux.texte) < 64 and flux.lire():
            pass
        entete = re.match(r'\s*\{\s*"publications"\s*:\s*\[', flux.texte)
        if not entete:
            raise JsonAgoraInvalide(
                "le JSON AGORA ne commence pas par {\"publications\": [")
        flux.i = entete.end()
        if flux.caractere() == "]":
            flux.i += 1
        else:
            while True:
                while True:
                    try:
                        publication, fin = decodeur.raw_decode(flux.texte, flux.i)
                        break
                    except json.JSONDecodeError as e:
                        # Objet coupé par la fin du bloc : on lit la suite.
                        if not flux.lire():
                            raise JsonAgoraInvalide(
                                f"JSON AGORA illisible ou tronqué : {e}") from e
                if not isinstance(publication, dict):
                    raise JsonAgoraInvalide("publication AGORA qui n'est pas un objet")
                flux.i = fin
                yield publication
                suivant = flux.caractere()
                if suivant == ",":
                    flux.i += 1
                    flux.caractere()
                    continue
                if suivant == "]":
                    flux.i += 1
                    break
                raise JsonAgoraInvalide(
                    f"JSON AGORA inattendu après une publication : {suivant!r}")
        if flux.caractere() != "}":
            raise JsonAgoraInvalide("JSON AGORA : clé en plus ou fichier tronqué")
        flux.i += 1
        if flux.caractere() != "":
            raise JsonAgoraInvalide("JSON AGORA : contenu après la fin du document")


def ecrire_vues(chemin_json: Path, dossier: Path,
                exiger_cles: bool = True) -> tuple[Path, dict]:
    """Écrit les dix vues dans `dossier/Vues_Separees`, retourne (dossier, comptes).

    `exiger_cles=False` ne sert qu'aux tests qui jouent un JSON minimal.
    """
    vues: set[str] = set()
    dossier_csv = Path(dossier) / "Vues_Separees"
    dossier_csv.mkdir(parents=True, exist_ok=True)
    comptes = {"publications": 0, "exercices": 0, "activites": 0, "actions": 0,
               "responsables": 0}
    with ExitStack() as pile:
        sorties = {}
        for nom, entete in ENTETES.items():
            f = pile.enter_context(
                open(dossier_csv / nom, "w", encoding="utf-8", newline=""))
            w = csv.writer(f, delimiter=";")
            w.writerow(entete)
            sorties[nom] = w.writerow
        inf = sorties["1_informations_generales.csv"]
        niv = sorties["6_niveaux_intervention.csv"]
        dom = sorties["7_domaines_intervention.csv"]
        act = sorties["8_objets_activites.csv"]
        sec = sorties["9_secteurs_activites.csv"]
        ame = sorties["10_actions_menees.csv"]
        dec = sorties["12_decisions_concernees.csv"]
        mia = sorties["13_ministeres_aai_api.csv"]
        obs = sorties["14_observations.csv"]
        exe = sorties["15_exercices.csv"]

        id_ex = id_act = id_ari = n_mia = 0
        try:
            for rid, p in enumerate(publications(chemin_json)):
                vues.update("publication." + k for k in p)
                categorie = p.get("categorieOrganisation") or {}
                vues.update("categorie." + k for k in categorie)
                inf((
                    rid, _texte(p.get("adresse")), _texte(p.get("codePostal")),
                    _texte(p.get("dateCessation")),
                    _texte(p.get("dateDernierePublicationActivite")),
                    _texte(p.get("datePremierePublication")),
                    _booleen(p.get("declarationOrgaAppartenance")),
                    _booleen(p.get("declarationTiers")),
                    _texte(p.get("denomination")), _texte(p.get("identifiantNational")),
                    _booleen(p.get("isActivitesPubliees")),
                    _texte(p.get("lienPageFacebook")), _texte(p.get("lienPageLinkedin")),
                    _texte(p.get("lienPageTwitter")), _texte(p.get("lienSiteWeb")),
                    _texte(p.get("motifDesinscription")),
                    _texte(p.get("motivationDesinscription")),
                    _texte(p.get("nomUsageHatvp")), _texte(p.get("pays")),
                    _texte(p.get("sigleHatvp")), _texte(p.get("typeIdentifiantNational")),
                    _texte(p.get("ville")), _texte(categorie.get("label")),
                    _booleen(categorie.get("notifSansChiffreAffaire")),
                ))
                listes = p.get("activites") or {}
                vues.update("listes." + k for k in listes)
                for niveau in listes.get("listNiveauIntervention") or []:
                    niv((niveau["label"], rid))
                for secteur in listes.get("listSecteursActivites") or []:
                    sec((secteur["label"], rid))
                for exercice in p.get("exercices") or []:
                    pc = exercice["publicationCourante"]
                    vues.update("exercice." + k for k in pc)
                    md, md_inf, md_sup = fourchette(pc.get("montantDepense"))
                    ca, ca_inf, ca_sup = fourchette(pc.get("chiffreAffaire"))
                    debut, fin = date_iso(pc.get("dateDebut")), date_iso(pc.get("dateFin"))
                    salaries = pc.get("nombreSalaries")
                    exe((
                        id_ex, rid, debut, fin,
                        _booleen(pc.get("noActivite")), _texte(pc.get("nombreActivite")),
                        _booleen(pc.get("dispenseDeclaration")),
                        _booleen(pc.get("activitesRIE")),
                        _booleen(pc.get("defautDeclaration")),
                        date_iso(pc.get("publicationDate")),
                        _booleen(pc.get("hasNotChiffreAffaire")), md,
                        "" if salaries is None else str(float(salaries)),
                        _texte(pc.get("dateLd")), _texte(pc.get("commentaire")), ca,
                        debut[:4], fin[:4], md_inf, md_sup, ca_inf, ca_sup,
                    ))
                    for activite in pc.get("activites") or []:
                        ap = activite["publicationCourante"]
                        vues.update("activite." + k for k in ap)
                        act((id_act, id_ex, date_iso(ap.get("publicationDate")),
                             _texte(ap.get("identifiantFiche")), _texte(ap.get("objet"))))
                        for domaine in ap.get("domainesIntervention") or []:
                            dom((domaine, id_act))
                        for action in ap.get("actionsRepresentationInteret") or []:
                            vues.update("action." + k for k in action)
                            obs((id_ari, id_act, _texte(action.get("observation"))))
                            autre_action = _texte(action.get("actionMeneeAutre"))
                            for menee in action.get("actionsMenees") or []:
                                ame((menee, id_ari, autre_action))
                            for decision in action.get("decisionsConcernees") or []:
                                dec((decision, id_ari))
                            autre_resp = _texte(action.get("responsablePublicAutre"))
                            # « reponsablesPublics » : orthographe de la HATVP ;
                            # la forme corrigée est acceptée si elle la corrige.
                            for valeur in (action.get("reponsablesPublics")
                                           or action.get("responsablesPublics") or []):
                                for resp, dpt in responsables(valeur):
                                    mia((id_ari, resp, dpt, autre_resp))
                                    n_mia += 1
                            id_ari += 1
                        id_act += 1
                    id_ex += 1
                comptes["publications"] = rid + 1
        except KeyError as e:
            # clé indexée directement (`publicationCourante`, `label`) absente
            raise JsonAgoraInvalide(f"clé attendue absente du JSON AGORA : {e}") from e
        comptes.update(exercices=id_ex, activites=id_act, actions=id_ari,
                       responsables=n_mia)
    # Une clé renommée en amont viderait une colonne sans erreur : on l'arrête ici.
    if "action.responsablesPublics" in vues:
        vues.add("action.reponsablesPublics")
    absentes = sorted(CLES_EXIGEES - vues)
    if exiger_cles and absentes:
        raise JsonAgoraInvalide(
            "clés attendues absentes de tout le JSON AGORA (renommées en amont ?) : "
            + ", ".join(absentes))
    if comptes["actions"] and not comptes["responsables"]:
        raise JsonAgoraInvalide(
            f"{comptes['actions']} actions mais aucun responsable public : "
            "la clé « reponsablesPublics » a probablement changé de nom")
    return dossier_csv, comptes
