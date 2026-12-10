"""Repli du lobbying : vues séparées reconstruites depuis le JSON intégral.

Le 09/12/2026, la HATVP a publié son zip de vues séparées sans aucun CSV
(déjà vu le 23/10) ; le JSON intégral restait publié. `pipelines.lobbying_json`
refait la mise à plat, et `ingest_lobbying.obtenir_vues` s'en sert quand le zip
est inutilisable. Ces tests tiennent les deux promesses du repli : des vues
IDENTIQUES à celles de la HATVP, et une origine toujours dite.

Fixture `fixtures/lobbying_json/agora_extrait.json` : les cinq publications
RÉELLES de la fixture CSV `fixtures/lobbying/` (vues officielles du 19/08/2026),
tirées du JSON intégral du 10/12/2026. Leurs exercices sont complets ; leurs
activités sont réduites aux 19 fiches que la fixture CSV porte, pour que les
deux jeux décrivent la même chose. Rien n'est fabriqué ni retouché : ces
fiches n'ont pas bougé entre les deux dates, et le test qui compare les vues
le prouve champ par champ.
"""

import collections
import csv
import json
import zipfile
from datetime import date
from pathlib import Path

import duckdb
import pytest
import requests

from pipelines import db, ingest_lobbying, lobbying_json
from pipelines.ingest_lobbying import FICHIERS_REQUIS, construire, ecrire_db
from pipelines.lobbying_json import (
    CLES_EXIGEES,
    ENTETES,
    JsonAgoraInvalide,
    date_iso,
    ecrire_vues,
    fourchette,
    publications,
    responsables,
)

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE_CSV = FIXTURES / "lobbying"
FIXTURE_JSON = FIXTURES / "lobbying_json" / "agora_extrait.json"
AUJOURDHUI = date(2026, 8, 19)


def _lire(dossier: Path, nom: str) -> list[dict]:
    with open(dossier / nom, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))


def _par_cles_naturelles(dossier: Path) -> dict:
    """Les dix vues, indexées sans les identifiants positionnels.

    Entité : (type, identifiant national) ; exercice : (entité, début, fin) ;
    activité : identifiant de fiche ; action : (fiche, rang dans la fiche).
    """
    inf = _lire(dossier, "1_informations_generales.csv")
    ent = {r["representants_id"]: (r["type_identifiant_national"],
                                   r["identifiant_national"]) for r in inf}
    exe = _lire(dossier, "15_exercices.csv")
    ex = {r["exercices_id"]: (ent[r["representants_id"]], r["date_debut"],
                              r["date_fin"]) for r in exe}
    act = _lire(dossier, "8_objets_activites.csv")
    fiche = {r["activite_id"]: r["identifiant_fiche"] for r in act}
    obs = _lire(dossier, "14_observations.csv")
    rang = collections.Counter()
    ari = {}
    for r in obs:
        f = fiche[r["activite_id"]]
        ari[r["action_representation_interet_id"]] = (f, rang[f])
        rang[f] += 1

    def groupe(nom, cle, *champs):
        out = collections.defaultdict(list)
        for r in _lire(dossier, nom):
            out[cle(r)].append(tuple(r[c] for c in champs))
        return {k: sorted(v) for k, v in out.items()}

    sans = lambda r, *ids: {k: v for k, v in r.items() if k not in ids}  # noqa: E731
    return {
        "inf": {ent[r["representants_id"]]: sans(r, "representants_id") for r in inf},
        "exe": {ex[r["exercices_id"]]: sans(r, "exercices_id", "representants_id")
                for r in exe},
        "act": {r["identifiant_fiche"]: (ex[r["exercices_id"]],
                                          r["date_publication_activite"],
                                          r["objet_activite"]) for r in act},
        "obs": {ari[r["action_representation_interet_id"]]: r["observation"]
                for r in obs},
        "niv": groupe("6_niveaux_intervention.csv",
                      lambda r: ent[r["representants_id"]], "niveau_intervention"),
        "sec": groupe("9_secteurs_activites.csv",
                      lambda r: ent[r["representants_id"]], "secteur_activite"),
        "dom": groupe("7_domaines_intervention.csv",
                      lambda r: fiche[r["activite_id"]],
                      "domaines_intervention_actions_menees"),
        "ame": groupe("10_actions_menees.csv",
                      lambda r: ari[r["action_representation_interet_id"]],
                      "action_menee", "action_menee_autre"),
        "dec": groupe("12_decisions_concernees.csv",
                      lambda r: ari[r["action_representation_interet_id"]],
                      "decision_concernee"),
        "mia": groupe("13_ministeres_aai_api.csv",
                      lambda r: ari[r["action_representation_interet_id"]],
                      "responsable_public", "departement_ministeriel",
                      "responsable_public_ou_dpt_ministeriel_autre"),
    }


@pytest.fixture()
def vues_json(tmp_path):
    dossier, comptes = ecrire_vues(FIXTURE_JSON, tmp_path)
    return dossier, comptes


# ---------------------------------------------------------------------------
# Fidélité à la mise à plat de la HATVP
# ---------------------------------------------------------------------------


def test_les_dix_vues_lues_par_le_pipeline_ont_les_entetes_officielles(vues_json):
    dossier, _ = vues_json
    assert set(ENTETES) == set(FICHIERS_REQUIS)
    for nom in FICHIERS_REQUIS:
        with open(dossier / nom, encoding="utf-8", newline="") as f:
            reconstruit = next(csv.reader(f, delimiter=";"))
        with open(FIXTURE_CSV / nom, encoding="utf-8", newline="") as f:
            officiel = next(csv.reader(f, delimiter=";"))
        assert reconstruit == officiel, nom


def test_vues_json_identiques_aux_vues_officielles(vues_json):
    """Toutes les vues, tous les champs, sur clés naturelles."""
    dossier, comptes = vues_json
    assert comptes == {"publications": 5, "exercices": 29, "activites": 19,
                       "actions": 19, "responsables": 38}
    officiel = _par_cles_naturelles(FIXTURE_CSV)
    reconstruit = _par_cles_naturelles(dossier)
    for vue in officiel:
        assert reconstruit[vue] == officiel[vue], vue


def test_construire_donne_le_meme_resultat_depuis_le_json(vues_json):
    """Bout en bout : mêmes entités, activités, agrégats et alertes."""
    dossier, _ = vues_json
    a = construire(FIXTURE_CSV, AUJOURDHUI)
    b = construire(dossier, AUJOURDHUI)

    def normaliser(d):
        nat = {e[0]: e[1] for e in d["entites"]}  # id positionnel → SIREN
        return {
            "entites": sorted((nat[e[0]],) + tuple(e[1:]) for e in d["entites"]),
            "activites": sorted((r[6], nat[r[1]]) + tuple(r[3:6]) + tuple(r[7:])
                                for r in d["activites"]),
            "agg_top": sorted((r[0], nat[r[1]]) + tuple(r[2:]) for r in d["agg_top"]),
            "alertes_defaut": sorted((nat[r[0]],) + tuple(r[1:])
                                     for r in d["alertes_defaut"]),
            **{k: sorted(d[k]) for k in (
                "agg_institutions", "agg_groupes_institutions", "agg_ministeres",
                "agg_budgets", "agg_trimestres")},
            "date_donnees": d["date_donnees"],
            "stats": d["stats"],
        }

    na, nb = normaliser(a), normaliser(b)
    assert na["entites"] and na["activites"] and na["alertes_defaut"]
    for cle in na:
        assert nb[cle] == na[cle], cle


# ---------------------------------------------------------------------------
# Règles de mise à plat
# ---------------------------------------------------------------------------


def test_fourchettes_au_format_des_vues():
    assert fourchette(None) == ("", "0", "0.0")
    assert fourchette("< 10 000 euros") == ("< 10 000 €", "0", "10000.0")
    assert fourchette("> = 10 000 euros et < 25 000 euros") == (
        "≥ 10 000 € et < 25 000 €", "10000", "25000.0")
    assert fourchette("> = 1 000 000 euros et < 1 250 000 euros") == (
        "≥ 1 000 000 € et < 1 250 000 €", "1000000", "1250000.0")
    assert fourchette("> = 10 000 000 euros") == ("≥ 10 000 000 €", "10000000", "inf")
    with pytest.raises(JsonAgoraInvalide):
        fourchette("entre 10 et 20 euros")


def test_responsables_coupes_comme_la_hatvp():
    # la virgule coupe, l'espace qui la suit reste : c'est ce que
    # PORTEFEUILLES_MINISTERIELS recompose (trim compris)
    assert responsables(
        "Membre du Gouvernement ou membre de cabinet ministériel - "
        "Economie et finances, Environnement, énergie et mer") == [
        ("Membre du Gouvernement ou membre de cabinet ministériel", "Economie et finances"),
        ("Membre du Gouvernement ou membre de cabinet ministériel", " Environnement"),
        ("Membre du Gouvernement ou membre de cabinet ministériel", " énergie et mer"),
    ]
    # catégorie à virgules sans précision : une seule ligne, intacte
    parl = ("Député, sénateur, collaborateur du Président de l'Assemblée nationale "
            "ou du Président du Sénat")
    assert responsables(parl) == [(parl, "")]


def test_dates():
    assert date_iso("29/04/2024 à 16:46:10") == "2024-04-29"
    assert date_iso("01-01-2026") == "2026-01-01"
    assert date_iso(None) == ""
    with pytest.raises(JsonAgoraInvalide):
        date_iso("2026-01-01")


# ---------------------------------------------------------------------------
# Lecture par blocs et JSON abîmé
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("taille_bloc", [1, 3, 7, 4096, 1 << 22])
def test_lecture_par_blocs_independante_de_la_taille(taille_bloc):
    attendu = json.loads(FIXTURE_JSON.read_text(encoding="utf-8"))["publications"]
    assert list(publications(FIXTURE_JSON, taille_bloc=taille_bloc)) == attendu


@pytest.mark.parametrize("contenu, attendu", [
    ('{"publications": []}', []),
    ('﻿{ "publications" : [ {"a": 1} , {"b": "é😀"} ] }\n', [{"a": 1}, {"b": "é😀"}]),
])
def test_formes_valides(tmp_path, contenu, attendu):
    chemin = tmp_path / "a.json"
    chemin.write_text(contenu, encoding="utf-8")
    assert list(publications(chemin, taille_bloc=2)) == attendu


@pytest.mark.parametrize("contenu", [
    '{"publications": [{"a": 1}, {"b": 2',          # tronqué dans un objet
    '{"publications": [{"a": 1}',                   # tronqué entre deux objets
    '{"publications": [{"a": 1}]',                  # accolade finale absente
    '{"publications": [{"a": 1}], "autre": 2}',     # clé en plus
    '{"publications": [{"a": 1}]} {}',              # contenu après la fin
    '{"publications": [1, 2]}',                     # pas des objets
    '{"autre": []}',                                # pas la bonne racine
    '',                                             # fichier vide
])
def test_json_abime_echoue_franchement(tmp_path, contenu):
    chemin = tmp_path / "a.json"
    chemin.write_text(contenu, encoding="utf-8")
    with pytest.raises(JsonAgoraInvalide):
        list(publications(chemin, taille_bloc=3))


def _json_une_action(tmp_path, cle_responsables):
    action = {"decisionsConcernees": ["Actes réglementaires"],
              "actionsMenees": ["Envoyer des pétitions, lettres ouvertes, tracts"],
              "tiers": []}
    if cle_responsables:
        action[cle_responsables] = ["Agent de l’État - Agent d’administration centrale de l’État"]
    pub = {"denomination": "X", "identifiantNational": "1", "exercices": [
        {"publicationCourante": {"dateDebut": "01-01-2025", "dateFin": "31-12-2025",
                                 "activites": [{"publicationCourante": {
                                     "publicationDate": "02/02/2025 à 10:00:00",
                                     "identifiantFiche": "F", "objet": "o",
                                     "domainesIntervention": [],
                                     "actionsRepresentationInteret": [action]}}]}}]}
    chemin = tmp_path / "a.json"
    chemin.write_text(json.dumps({"publications": [pub]}), encoding="utf-8")
    return chemin


def test_cle_des_responsables_renommee_en_amont(tmp_path):
    # orthographe corrigée par la HATVP : toujours lue
    _, comptes = ecrire_vues(_json_une_action(tmp_path, "responsablesPublics"),
                             tmp_path, exiger_cles=False)
    assert comptes["responsables"] == 1
    # clé disparue : la vue 13 serait vide sans erreur, on s'arrête
    with pytest.raises(JsonAgoraInvalide, match="reponsablesPublics"):
        ecrire_vues(_json_une_action(tmp_path, None), tmp_path, exiger_cles=False)


def test_orthographe_corrigee_sur_la_fixture_reelle(tmp_path, vues_json):
    texte = FIXTURE_JSON.read_text(encoding="utf-8")
    assert '"reponsablesPublics":' in texte
    corrige = tmp_path / "corrige.json"
    corrige.write_text(texte.replace('"reponsablesPublics":', '"responsablesPublics":'),
                       encoding="utf-8")
    dossier, _ = ecrire_vues(corrige, tmp_path / "c")
    assert _par_cles_naturelles(dossier) == _par_cles_naturelles(vues_json[0])


@pytest.mark.parametrize("cle", sorted(CLES_EXIGEES))
def test_toute_cle_exigee_renommee_en_amont_arrete_le_repli(tmp_path, cle):
    """Relecture du 10/12/2026 : `defautDeclaration` renommée vidait la liste
    des organisations en défaut sans aucune erreur (0 alerte au lieu de 2)."""
    nom = cle.split(".", 1)[1]
    texte = FIXTURE_JSON.read_text(encoding="utf-8")
    assert f'"{nom}":' in texte
    renomme = tmp_path / "renomme.json"
    renomme.write_text(texte.replace(f'"{nom}":', f'"{nom}Renommee":'), encoding="utf-8")
    with pytest.raises(JsonAgoraInvalide, match=nom):
        ecrire_vues(renomme, tmp_path)


def test_champs_autre_et_ordre_des_actions(tmp_path):
    """Ce que la fixture réelle ne porte pas : plusieurs actions dans une
    fiche, et les champs « autre », recopiés sur chaque ligne de l'action."""
    actions = [
        {"reponsablesPublics": ["Membre du Gouvernement ou membre de cabinet "
                                "ministériel - Economie et finances, Autres : à préciser"],
         "responsablePublicAutre": "Ministère de l'industrie",
         "decisionsConcernees": ["Lois, y compris constitutionnelles"],
         "actionsMenees": ["Autres : à préciser", "Envoyer des pétitions, lettres ouvertes, tracts"],
         "actionMeneeAutre": "Tribune", "observation": "première"},
        {"reponsablesPublics": ["Collaborateur du Président de la République"],
         "decisionsConcernees": [], "actionsMenees": [], "observation": "seconde"},
    ]
    pub = {"exercices": [{"publicationCourante": {
        "dateDebut": "01-01-2025", "dateFin": "31-12-2025",
        "activites": [{"publicationCourante": {
            "publicationDate": "02/02/2025 à 10:00:00", "identifiantFiche": "F",
            "objet": "o", "domainesIntervention": [],
            "actionsRepresentationInteret": actions}}]}}]}
    chemin = tmp_path / "a.json"
    chemin.write_text(json.dumps({"publications": [pub]}), encoding="utf-8")
    dossier, comptes = ecrire_vues(chemin, tmp_path, exiger_cles=False)
    assert comptes["actions"] == 2
    assert [(r["action_representation_interet_id"], r["activite_id"], r["observation"])
            for r in _lire(dossier, "14_observations.csv")] == [
        ("0", "0", "première"), ("1", "0", "seconde")]
    assert [tuple(r.values()) for r in _lire(dossier, "13_ministeres_aai_api.csv")] == [
        ("0", "Membre du Gouvernement ou membre de cabinet ministériel",
         "Economie et finances", "Ministère de l'industrie"),
        ("0", "Membre du Gouvernement ou membre de cabinet ministériel",
         " Autres : à préciser", "Ministère de l'industrie"),
        ("1", "Collaborateur du Président de la République", "", ""),
    ]
    assert [tuple(r.values()) for r in _lire(dossier, "10_actions_menees.csv")] == [
        ("Autres : à préciser", "0", "Tribune"),
        ("Envoyer des pétitions, lettres ouvertes, tracts", "0", "Tribune"),
    ]


# ---------------------------------------------------------------------------
# Repli dans le pipeline, et origine dite
# ---------------------------------------------------------------------------


def _zip(chemin: Path, fichiers: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(chemin, "w") as z:
        for nom, octets in fichiers.items():
            z.writestr(nom, octets)
    return chemin


@pytest.fixture()
def amont(tmp_path, monkeypatch):
    """`telecharger` simulé : la HATVP sert ce que le test a posé."""
    servi = {}

    def telecharger(url, dest, max_age_heures=None, **_):
        source = servi[url]
        if isinstance(source, Exception):
            raise source
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(source.read_bytes())
        return dest

    monkeypatch.setattr(ingest_lobbying, "telecharger", telecharger)
    monkeypatch.setattr(ingest_lobbying, "DOSSIER_RAW", tmp_path / "raw")
    servi[lobbying_json.URL_JSON] = FIXTURE_JSON
    return servi


def test_zip_complet_pas_de_repli(tmp_path, amont):
    amont[ingest_lobbying.URL_ZIP] = _zip(tmp_path / "ok.zip", {
        f"Vues_Separees/{nom}": (FIXTURE_CSV / nom).read_bytes()
        for nom in FICHIERS_REQUIS})
    amont[lobbying_json.URL_JSON] = RuntimeError("le JSON ne doit pas être lu")
    dossier, origine = ingest_lobbying.obtenir_vues(None)
    assert origine["code"] == "zip"
    assert origine["url"] == ingest_lobbying.URL_ZIP
    assert _par_cles_naturelles(dossier) == _par_cles_naturelles(FIXTURE_CSV)


@pytest.mark.parametrize("panne, motif", [
    ("vide", "zip publié sans toutes ses vues"),   # le cas du 09/12/2026
    ("vue vide", "zip publié sans toutes ses vues"),
    ("vue corrompue", "zip publié sans toutes ses vues"),
    ("illisible", "zip illisible"),
    ("injoignable", "zip injoignable"),
])
def test_repli_sur_le_json_et_origine_dite(tmp_path, amont, caplog, panne, motif):
    if panne == "vide":
        amont[ingest_lobbying.URL_ZIP] = _zip(tmp_path / "vide.zip", {
            # ce que contenait le zip du 09/12/2026, CSV mis à part
            "Vues_Separees/documentation_vues_separees.xlsx": b"PK"})
    elif panne in ("vue vide", "vue corrompue"):
        vues = {f"Vues_Separees/{nom}": (FIXTURE_CSV / nom).read_bytes()
                for nom in FICHIERS_REQUIS}
        vues["Vues_Separees/15_exercices.csv"] = b"" if panne == "vue vide" else b"x" * 5000
        chemin = _zip(tmp_path / "abime.zip", vues)
        if panne == "vue corrompue":   # flux deflate cassé au milieu du membre
            with zipfile.ZipFile(chemin, "w", zipfile.ZIP_DEFLATED) as z:
                for nom, octets in vues.items():
                    z.writestr(nom, octets)
            brut = bytearray(chemin.read_bytes())
            debut = brut.find(b"15_exercices.csv") + len("15_exercices.csv")
            brut[debut:debut + 12] = b"\xff" * 12
            chemin.write_bytes(bytes(brut))
        amont[ingest_lobbying.URL_ZIP] = chemin
    elif panne == "illisible":
        (tmp_path / "abime.zip").write_bytes(b"<html>erreur</html>")
        amont[ingest_lobbying.URL_ZIP] = tmp_path / "abime.zip"
    else:
        amont[ingest_lobbying.URL_ZIP] = requests.ConnectionError("hatvp.fr")

    dossier, origine = ingest_lobbying.obtenir_vues(None)

    assert origine["code"] == "json"
    assert origine["url"] == lobbying_json.URL_JSON
    assert motif in origine["phrase"]
    assert any(r.levelname == "WARNING" and "REPLI" in r.getMessage()
               for r in caplog.records)
    assert _par_cles_naturelles(dossier) == _par_cles_naturelles(FIXTURE_CSV)

    # l'origine arrive jusqu'à meta_sources et aux alertes
    donnees = construire(dossier, AUJOURDHUI)
    donnees["origine"] = origine
    conn = db.init_db(chemin=tmp_path / "l.db")
    try:
        ecrire_db(conn, donnees)
        meta = conn.execute(
            "SELECT url, notes FROM meta_sources WHERE source_id = 'S4'").fetchone()
        assert meta["url"] == lobbying_json.URL_JSON
        assert "reconstruites depuis le JSON intégral" in meta["notes"]
        assert motif in meta["notes"]
        agregat = conn.execute(
            "SELECT source_url FROM alertes "
            "WHERE id = 'lobbying_declaration_incomplete:agregat'").fetchone()
        assert agregat["source_url"] == lobbying_json.URL_JSON
    finally:
        conn.close()


def test_sans_zip_ni_json_echec_franc(tmp_path, amont):
    amont[ingest_lobbying.URL_ZIP] = requests.ConnectionError("hatvp.fr")
    amont[lobbying_json.URL_JSON] = requests.ConnectionError("hatvp.fr")
    with pytest.raises(requests.ConnectionError):
        ingest_lobbying.obtenir_vues(None)


def test_json_illisible_apres_zip_vide_echec_franc(tmp_path, amont):
    amont[ingest_lobbying.URL_ZIP] = _zip(tmp_path / "vide.zip", {"documentation_vues_separees.xlsx": b""})
    (tmp_path / "tronque.json").write_text('{"publications": [{"a"', encoding="utf-8")
    amont[lobbying_json.URL_JSON] = tmp_path / "tronque.json"
    with pytest.raises(JsonAgoraInvalide):
        ingest_lobbying.obtenir_vues(None)


def test_vues_officielles_par_defaut_dans_les_notes(tmp_path):
    """Sans origine posée (appel direct d'ecrire_db), c'est le zip qui est dit."""
    conn = db.init_db(chemin=tmp_path / "l.db")
    try:
        ecrire_db(conn, construire(FIXTURE_CSV, AUJOURDHUI))
        meta = conn.execute(
            "SELECT url, notes FROM meta_sources WHERE source_id = 'S4'").fetchone()
        assert meta["url"] == ingest_lobbying.URL_ZIP
        assert "le JSON intégral ne sert qu'en repli" in meta["notes"]
        assert "reconstruites" not in meta["notes"]
    finally:
        conn.close()


def test_le_module_n_ecrit_que_les_dix_vues(vues_json):
    dossier, _ = vues_json
    assert sorted(p.name for p in dossier.iterdir()) == sorted(FICHIERS_REQUIS)


def test_csv_relisible_avec_retours_a_la_ligne(tmp_path):
    """Un champ multiligne (adresse) reste UN enregistrement."""
    pub = {"denomination": "X", "identifiantNational": "1",
           "adresse": "X\r\n13 17\r\n15 RUE PAGES", "exercices": []}
    chemin = tmp_path / "a.json"
    chemin.write_text(json.dumps({"publications": [pub]}), encoding="utf-8")
    dossier, _ = ecrire_vues(chemin, tmp_path, exiger_cles=False)
    # relu comme le pipeline le relit : DuckDB, via `_rc`
    lignes = duckdb.connect().execute(
        f"SELECT denomination, adresse FROM {ingest_lobbying._rc(dossier, '1_informations_generales.csv')}"
    ).fetchall()
    assert lignes == [("X", "X\r\n13 17\r\n15 RUE PAGES")]
