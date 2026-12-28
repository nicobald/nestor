"""Tests de collecte.py : aucun appel réseau (faux client), base temporaire.

Lancer : uv run --with pytest python -m pytest tests/
"""

import json
import httpx
import pytest

import collecte

JOUR = "2026-12-26"


@pytest.fixture
def c(tmp_path):
    return collecte.db(tmp_path / "test.db")


def client(reponses: dict) -> httpx.Client:
    """Faux réseau : `reponses` associe un morceau d'adresse à un JSON (ou à un code d'erreur)."""
    def repondre(requete: httpx.Request) -> httpx.Response:
        for morceau, contenu in reponses.items():
            if morceau in str(requete.url):
                return httpx.Response(contenu) if isinstance(contenu, int) else httpx.Response(200, json=contenu)
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(repondre))


def offre(url="https://exemple.fr/1", intitule="Alternance cybersécurité", texte="Le texte.") -> dict:
    return {"url": url, "entreprise": "Acme", "intitule": intitule, "lieu": "Nice", "contrat": "", "publie_le": "2026-12-20", "texte": texte}


@pytest.mark.parametrize("intitule", [
    "Alternance - Analyste SOC H/F", "Stagiaire Pentester", "Junior AI Engineer", "Apprenti développeur IA",
    "Werkstudent Cyber Security (m/w/d)", "Intern, Machine Learning", "Alternant(e) Ingénieur Sécurité Cloud",
    "Stage - Développeur Full Stack & agentique", "(Junior) Agentic Engineer",
    "Stage - Développement d'un agent IA - Défense & Sécurité - Toulouse",
])
def test_un_intitule_du_domaine_et_du_bon_niveau_est_retenu(intitule):
    assert collecte.retenue(intitule)


@pytest.mark.parametrize("intitule", [
    "Alternance - Assistant Manager H/F",          # niveau sans domaine
    "Senior Security Engineer",                    # domaine, mais exclu
    "Ingénieur Cybersécurité",                     # domaine sans niveau
    "Alternance Lead Data Scientist",              # exclu
    "Stage - Chargé de communication",             # « stage » sans domaine
    "Junior Account Executive, Maintenance",       # « ai » au milieu d'un mot ne compte pas
    "Internal Auditor IA junior senior",           # exclu
    "AGENT DE RESERVATIONS (F/H/X) - STAGE",       # « agent » seul n'est pas de l'IA
    "Stage - PMO / Gestion de Contrats - Défense & Sécurité - Rungis",   # nom de division, pas le métier
])
def test_un_intitule_hors_cible_est_ecarte(intitule):
    assert not collecte.retenue(intitule)


def test_en_texte_garde_les_listes_et_retire_les_balises():
    texte = collecte.en_texte("&lt;p&gt;Missions&amp;nbsp;:&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Docker&lt;/li&gt;&lt;li&gt;Python &amp;amp; Linux&lt;/li&gt;&lt;/ul&gt;")

    assert texte == "Missions :\n\n- Docker\n- Python & Linux"


def test_une_offre_deja_vue_n_est_pas_enregistree_deux_fois(c):
    assert collecte.enregistrer(c, "ashby:acme", [offre()], JOUR) == 1
    assert collecte.enregistrer(c, "ashby:acme", [offre(), offre(url="https://exemple.fr/2")], JOUR) == 1


def test_une_offre_sans_adresse_ou_sans_texte_n_est_pas_enregistree(c):
    assert collecte.enregistrer(c, "ashby:acme", [offre(url=""), offre(texte="  ")], JOUR) == 0


def test_smartrecruiters_ne_va_chercher_le_detail_que_des_offres_retenues():
    reseau = client({
        "/postings/7": {"postingUrl": "https://jobs.exemple/7", "jobAd": {"sections": {
            "jobDescription": {"text": "<p>Surveiller le SOC</p>"}, "qualifications": {"text": "<ul><li>Linux</li></ul>"}}}},
        "/postings/8": 500,                           # si le détail de l'offre écartée était demandé, la source tomberait
        "/postings": {"totalFound": 2, "content": [
            {"id": "7", "name": "Alternance Analyste SOC", "company": {"name": "Acme"}, "releasedDate": "2026-12-17T08:19:00Z",
             "location": {"fullLocation": "Nice, France"}, "typeOfEmployment": {"label": "Part-time"}},
            {"id": "8", "name": "Alternance Assistant Manager"}]},
    })

    publiees, gardees = collecte.smartrecruiters(reseau, "Acme")

    assert publiees == 2 and len(gardees) == 1
    assert gardees[0] == {"url": "https://jobs.exemple/7", "entreprise": "Acme", "intitule": "Alternance Analyste SOC",
                          "lieu": "Nice, France", "contrat": "Part-time", "publie_le": "2026-12-17", "a_distance": False,
                          "texte": "Surveiller le SOC\n\n- Linux"}


def test_greenhouse_filtre_les_intitules_et_nettoie_le_html():
    reseau = client({"/boards/acme/jobs": {"jobs": [
        {"title": "Intern Applied AI", "absolute_url": "https://gh.exemple/1", "company_name": "Acme",
         "location": {"name": "Madrid"}, "first_published": "2026-11-18T06:32:17-05:00", "content": "&lt;p&gt;Build agents&lt;/p&gt;"},
        {"title": "Account Executive", "absolute_url": "https://gh.exemple/2", "content": "x"}]}})

    publiees, gardees = collecte.greenhouse(reseau, "acme")

    assert publiees == 2 and [(o["intitule"], o["lieu"], o["publie_le"], o["texte"]) for o in gardees] == [
        ("Intern Applied AI", "Madrid", "2026-11-18", "Build agents")]


def test_ashby_ignore_les_offres_non_listees():
    reseau = client({"/job-board/acme": {"jobs": [
        {"title": "Security Engineer Junior", "jobUrl": "https://ashby.exemple/1", "location": "Paris", "employmentType": "FullTime",
         "publishedAt": "2026-12-21T10:40:36+00:00", "isListed": True, "descriptionPlain": "GRC."},
        {"title": "Junior Security Analyst", "jobUrl": "https://ashby.exemple/2", "isListed": False, "descriptionPlain": "Caché."}]}})

    publiees, gardees = collecte.ashby(reseau, "acme")

    assert publiees == 1 and [o["url"] for o in gardees] == ["https://ashby.exemple/1"]
    assert gardees[0]["entreprise"] == "Acme" and gardees[0]["texte"] == "GRC."


def test_une_source_en_panne_est_signalee_sans_arreter_les_autres(c):
    reseau = client({"/job-board/enpanne": 503, "/job-board/acme": {"jobs": [
        {"title": "Stagiaire cybersécurité", "jobUrl": "https://ashby.exemple/1", "descriptionPlain": "Texte."}]}})
    sources = [{"ats": "ashby", "id": "enpanne"}, {"ats": "ashby", "id": "acme"}]

    bilan = collecte.collecter(c, sources, reseau, JOUR)

    assert "503" in bilan[0]["erreur"] and bilan[0]["nouvelles"] == 0
    assert bilan[1] == {"source": "ashby:acme", "publiees": 1, "retenues": 1, "nouvelles": 1, "erreur": ""}


def test_une_reponse_qui_n_est_pas_du_json_est_une_panne():
    reseau = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>maintenance</html>")))

    with pytest.raises(collecte.SourceEnPanne):
        collecte.ashby(reseau, "acme")


def test_les_offres_a_noter_sortent_des_plus_recentes_et_disparaissent_une_fois_notees(c):
    ancienne = {**offre(url="https://exemple.fr/a"), "publie_le": "2026-11-01"}
    recente = {**offre(url="https://exemple.fr/b"), "publie_le": "2026-12-24"}
    collecte.enregistrer(c, "ashby:acme", [ancienne, recente], JOUR)
    c.execute("UPDATE offres SET localisee_le = ?", (JOUR,))

    premiere = collecte.a_noter(c, 1)
    collecte.noter(c, premiere[0], {"note": 80, "fiable": True}, JOUR)

    assert premiere[0]["url"] == "https://exemple.fr/b"
    assert [o["url"] for o in collecte.a_noter(c, 5)] == ["https://exemple.fr/a"]


def test_le_classement_met_les_notes_fiables_d_abord(c):
    collecte.enregistrer(c, "ashby:acme", [offre(url=f"https://exemple.fr/{n}") for n in "abc"], JOUR)
    for url, note, fiable in (("a", 100, False), ("b", 60, True), ("c", 90, True)):
        collecte.noter(c, {"url": f"https://exemple.fr/{url}"}, {"note": note, "fiable": fiable}, JOUR)

    assert [(ligne[0], ligne[1]) for ligne in collecte.classement(c)] == [(90, 1), (60, 1), (100, 0)]


def test_le_vrai_fichier_de_sources_est_valide():
    assert len(collecte.charger_sources()) > 5


def test_une_source_au_logiciel_inconnu_est_refusee(tmp_path):
    fichier = tmp_path / "sources.toml"
    fichier.write_text('[[entreprises]]\nats = "inconnu"\nid = "acme"\n', encoding="utf-8")

    with pytest.raises(ValueError, match="invalide"):
        collecte.charger_sources(fichier)


# --- Lieux, envoi du matin, avis ---------------------------------------------

POINTS = [("42 Nice", (43.70, 7.27)), ("42 Paris", (48.86, 2.35))]
CARNET = {"Antibes, France": (43.58, 7.12), "Pittsburgh, PA, United States": (40.44, -79.99)}


def nominatim() -> httpx.Client:
    def repondre(requete: httpx.Request) -> httpx.Response:
        point = CARNET.get(requete.url.params["q"])
        return httpx.Response(200, json=[{"lat": str(point[0]), "lon": str(point[1])}] if point else [])
    return httpx.Client(transport=httpx.MockTransport(repondre))


def resultat(note=80, fiable=True, trous=(), ecarts=()) -> dict:
    return {"note": note, "fiable": fiable, "trous": list(trous),
            "fiche": {"contrat": "alternance", "debut": "mars 2027"}, "rapprochement": {"ecarts": list(ecarts)}}


def base_situee(c, *lieux_des_offres) -> None:
    for n, lieu in enumerate(lieux_des_offres):
        collecte.enregistrer(c, "ashby:acme", [{**offre(url=f"https://exemple.fr/{n}"), "lieu": lieu}], JOUR)
    collecte.localiser(c, POINTS, nominatim(), JOUR, pause=0)


def test_localiser_donne_le_campus_le_plus_proche_et_la_distance(c):
    base_situee(c, "Antibes, France", "Pittsburgh, PA, United States")

    lignes = c.execute("SELECT lieu, campus, distance_km FROM offres ORDER BY url").fetchall()

    assert lignes[0][1] == "42 Nice" and 15 < lignes[0][2] < 25
    assert lignes[1][1] == "42 Paris" and lignes[1][2] > 5000


def test_une_offre_loin_de_tout_campus_n_est_pas_notee(c):
    base_situee(c, "Antibes, France", "Pittsburgh, PA, United States")

    assert [o["lieu"] for o in collecte.a_noter(c, 10)] == ["Antibes, France"]


def test_une_offre_sans_ville_ou_introuvable_reste_a_portee(c):
    base_situee(c, "Anywhere in France", "Village Inconnu")

    assert len(collecte.a_noter(c, 10)) == 2


def test_une_offre_pas_encore_situee_n_est_pas_notee(c):
    collecte.enregistrer(c, "ashby:acme", [offre()], JOUR)

    assert collecte.a_noter(c, 10) == []


def test_le_matin_n_envoie_que_les_notes_fiables_au_dessus_du_seuil_et_une_seule_fois(c):
    base_situee(c, "Antibes, France", "Antibes, France", "Antibes, France")
    for n, r in enumerate((resultat(90), resultat(40), resultat(100, fiable=False))):
        collecte.noter(c, {"url": f"https://exemple.fr/{n}"}, r, JOUR)
    envois = []

    premier = collecte.envoyer_matin(c, [], JOUR, lambda texte, boutons=None: envois.append((texte, boutons)))
    second = collecte.envoyer_matin(c, [], JOUR, lambda texte, boutons=None: envois.append((texte, boutons)))

    assert (premier, second) == (1, 0) and len(envois) == 2      # l'en-tête, puis l'offre à 90
    assert "[90/100] Acme" in envois[1][0] and "42 Nice à" in envois[1][0] and "https://exemple.fr/0" in envois[1][0]
    assert [b["callback_data"][:4] for b in envois[1][1][0]] == ["of+:", "of-:"]


def test_le_matin_ne_derange_pas_quand_il_n_y_a_rien(c):
    envois = []

    assert collecte.envoyer_matin(c, [], JOUR, lambda texte, boutons=None: envois.append(texte)) == 0
    assert envois == []


def test_le_matin_signale_une_source_en_panne_meme_sans_offre(c):
    envois = []
    bilan = [{"source": "ashby:acme", "publiees": 0, "retenues": 0, "nouvelles": 0, "erreur": "503"}]

    collecte.envoyer_matin(c, bilan, JOUR, lambda texte, boutons=None: envois.append(texte))

    assert len(envois) == 1 and "ashby:acme" in envois[0]


def test_le_message_d_une_offre_montre_les_trous_et_les_ecarts(c):
    base_situee(c, "Antibes, France")
    collecte.noter(c, {"url": "https://exemple.fr/0"}, resultat(trous=["SIEM"], ecarts=["Bac+5 demandé."]), JOUR)

    texte = collecte.message(collecte.a_envoyer(c)[0])

    assert "Il te manque : SIEM" in texte and "Bac+5 demandé." in texte and "alternance · début mars 2027" in texte


def test_une_base_d_avant_les_lieux_recoit_les_nouvelles_colonnes(tmp_path):
    import sqlite3
    chemin = tmp_path / "vieille.db"
    sqlite3.connect(chemin).execute("""CREATE TABLE offres (url TEXT PRIMARY KEY, source TEXT NOT NULL, entreprise TEXT NOT NULL,
        intitule TEXT NOT NULL, lieu TEXT, contrat TEXT, publie_le TEXT, texte TEXT NOT NULL, vue_le TEXT NOT NULL,
        note INTEGER, fiable INTEGER, resultat TEXT, notee_le TEXT)""").connection.commit()

    colonnes = {ligne[1] for ligne in collecte.db(chemin).execute("PRAGMA table_info(offres)")}

    assert {"campus", "distance_km", "localisee_le", "envoyee_le", "avis"} <= colonnes


def test_le_minuteur_lance_le_passage_du_matin_chaque_jour():
    service, minuteur = collecte.units()

    assert "collecte.py matin" in service and "OnCalendar=*-*-* 09:30" in minuteur and "Persistent=true" in minuteur


# --- Ordre d'envoi : contrat, places qui paient bien, télétravail -------------

def noter_avec(c, n, note, contrat, **fiche):
    r = resultat(note)
    r["fiche"] = {"contrat": contrat, "debut": None, **fiche}
    collecte.noter(c, {"url": f"https://exemple.fr/{n}"}, r, JOUR)


def test_les_alternances_et_les_cdi_passent_avant_les_stages_meme_mieux_notes(c):
    base_situee(c, "Antibes, France", "Antibes, France", "Antibes, France", "Antibes, France")
    for n, (note, contrat) in enumerate(((100, "stage"), (65, "alternance"), (80, "CDI"), (90, "non précisé"))):
        noter_avec(c, n, note, contrat)

    assert [(o["contrat"], o["note"]) for o in collecte.a_envoyer(c)] == [
        ("CDI", 80), ("alternance", 65), ("non précisé", 90), ("stage", 100)]


def test_une_place_qui_paie_bien_remonte_a_contrat_egal(c):
    collecte.enregistrer(c, "ashby:acme", [{**offre(url="https://exemple.fr/0"), "lieu": "Antibes, France"},
                                           {**offre(url="https://exemple.fr/1"), "lieu": "Monaco"}], JOUR)
    c.execute("UPDATE offres SET localisee_le = ?, campus = '42 Nice', distance_km = 15", (JOUR,))
    noter_avec(c, 0, 80, "alternance")
    noter_avec(c, 1, 75, "alternance")

    envoi = collecte.a_envoyer(c)

    assert [o["lieu"] for o in envoi] == ["Monaco", "Antibes, France"]
    assert envoi[0]["atouts"] == ["Monaco", "place qui paie bien"] and "⭐ Monaco · place qui paie bien" in collecte.message(envoi[0])


@pytest.mark.parametrize("campus, km, lieu, attendu", [
    ("42 Paris", 7, "Puteaux, IDF, France", True),           # capitale
    ("42 Lausanne", 50, "Genève, Suisse", True),
    ("42 Paris", 400, "Brest, France", False),               # le campus le plus proche est loin : pas la capitale
    (None, None, "Leideleng, Distrikt Luxemburg, Luxembourg", True),   # lieu mal situé, rattrapé par le texte
    ("42 Nice", 22, "Valbonne, France", False),
])
def test_les_places_qui_paient_bien_sont_reconnues(campus, km, lieu, attendu):
    assert ("place qui paie bien" in collecte.atouts({"campus": campus, "distance_km": km, "lieu": lieu})) is attendu


def test_le_teletravail_complet_est_un_atout_qu_il_vienne_du_site_ou_de_la_fiche():
    fiche_a_distance = '{"fiche": {"teletravail_complet": true}}'

    assert collecte.atouts({"lieu": "Berlin", "a_distance": 1}) == ["télétravail complet"]
    assert collecte.atouts({"lieu": "Berlin", "resultat": fiche_a_distance}) == ["télétravail complet"]
    assert collecte.atouts({"lieu": "Berlin", "resultat": '{"fiche": {"teletravail": "2 jours par semaine"}}'}) == []


def test_une_offre_en_teletravail_complet_loin_de_tout_campus_reste_a_portee(c):
    collecte.enregistrer(c, "ashby:acme", [{**offre(), "lieu": "Pittsburgh, PA, United States", "a_distance": True}], JOUR)
    collecte.localiser(c, POINTS, nominatim(), JOUR, pause=0)

    assert len(collecte.a_noter(c, 10)) == 1


def test_recollecter_une_offre_connue_met_a_jour_son_teletravail(c):
    collecte.enregistrer(c, "ashby:acme", [offre()], JOUR)
    collecte.enregistrer(c, "ashby:acme", [{**offre(), "a_distance": True}], JOUR)

    assert c.execute("SELECT a_distance FROM offres").fetchone()[0] == 1


def test_ashby_signale_le_teletravail_complet():
    reseau = client({"/job-board/acme": {"jobs": [{"title": "Junior Security Engineer", "jobUrl": "https://ashby.exemple/1",
                                                   "workplaceType": "Remote", "descriptionPlain": "Texte."}]}})

    assert collecte.ashby(reseau, "acme")[1][0]["a_distance"] is True


def test_une_alternance_reservee_a_l_apprentissage_n_est_pas_envoyee_a_qui_ne_peut_pas_la_signer(c):
    base_situee(c, "Antibes, France", "Antibes, France")
    noter_avec(c, 0, 90, "alternance", apprentissage_seulement=True)
    noter_avec(c, 1, 70, "alternance")

    pro = collecte.a_envoyer(c, contrat_alternance="contrat de professionnalisation")

    assert [o["note"] for o in pro] == [70]
    assert [o["note"] for o in collecte.a_envoyer(c, contrat_alternance="apprentissage")] == [90, 70]


def test_lever_rend_les_offres_du_domaine_avec_leur_texte_complet():
    reseau = client({"/postings/acme": [
        {"text": "Junior Security Engineer", "hostedUrl": "https://jobs.lever.co/acme/1", "createdAt": 1797075639173,
         "categories": {"location": "Geneva", "commitment": "Full-Time"}, "workplaceType": "hybrid",
         "descriptionPlain": "Le poste.", "lists": [{"text": "Profil", "content": "<li>Linux</li>"}], "additionalPlain": "En plus."},
        {"text": "Account Director", "hostedUrl": "https://jobs.lever.co/acme/2", "categories": {}}]})

    publiees, offres = collecte.lever(reseau, "acme")

    assert publiees == 2 and len(offres) == 1
    assert (offres[0]["lieu"], offres[0]["contrat"], offres[0]["a_distance"]) == ("Geneva", "Full-Time", False)
    assert offres[0]["texte"] == "Le poste.\n\nProfil\n- Linux\n\nEn plus." and offres[0]["publie_le"].startswith("2026-12")


def test_une_panne_de_geocodage_laisse_l_offre_a_situer_pour_le_lendemain(c):
    collecte.enregistrer(c, "ashby:acme", [{**offre(), "lieu": "Pittsburgh, PA, United States"}], JOUR)
    en_panne = httpx.Client(transport=httpx.MockTransport(lambda requete: httpx.Response(503)))

    assert collecte.localiser(c, POINTS, en_panne, JOUR, pause=0) == 0
    assert collecte.a_noter(c, 10) == []                    # pas située : ni notée ni envoyée
    assert collecte.localiser(c, POINTS, nominatim(), JOUR, pause=0) == 1


def test_sans_campus_situes_aucune_offre_n_est_classee(c):
    collecte.enregistrer(c, "ashby:acme", [{**offre(), "lieu": "Antibes, France"}], JOUR)

    assert collecte.localiser(c, [], nominatim(), JOUR, pause=0) == 0
    assert c.execute("SELECT localisee_le FROM offres").fetchone() == (None,)


def test_un_lecteur_qui_leve_une_erreur_imprevue_est_porte_au_bilan(c, monkeypatch):
    def casse(client_, ident):
        raise KeyError("title")
    monkeypatch.setitem(collecte.LECTEURS, "ashby", casse)

    bilan = collecte.collecter(c, [{"ats": "ashby", "id": "acme"}], client({}), JOUR)

    assert "KeyError" in bilan[0]["erreur"]


@pytest.mark.parametrize("intitule, lieu", [
    ("Technicien informatique", "Monaco"), ("Développeur Python", "Sophia Antipolis, France"),
    ("Administrateur systèmes et réseaux", "Nice, Provence-Alpes-Côte d'Azur, France"), ("Software Engineer", "Valbonne, France")])
def test_autour_de_nice_et_monaco_tout_poste_informatique_est_retenu(intitule, lieu):
    assert collecte.retenue(intitule, lieu) is True


@pytest.mark.parametrize("intitule, lieu", [
    ("Développeur Python", "Paris, France"), ("Technicien informatique", ""), ("Commercial terrain", "Monaco"),
    ("Directeur des systèmes d'information", "Nice, France"), ("Senior Software Engineer", "Sophia Antipolis, France"),
    ("Architecte Cloud", "Biot, France"), ("Chef(fe) de projet opérationnel IT", "Biot, France"),
    ("Développeur Golang confirmé H/F", "Biot, France"), ("Développeur/euse Expérimenté/e - Java", "Biot, France")])
def test_l_elargissement_ne_vaut_ni_ailleurs_ni_pour_les_postes_hors_informatique_ou_de_direction(intitule, lieu):
    assert collecte.retenue(intitule, lieu) is False


def test_smartrecruiters_retient_un_poste_informatique_de_la_zone_prioritaire():
    liste = {"totalFound": 2, "content": [
        {"id": "1", "name": "Développeur Python", "location": {"fullLocation": "Sophia Antipolis, France"}, "company": {"name": "Acme"}},
        {"id": "2", "name": "Développeur Python", "location": {"fullLocation": "Paris, France"}, "company": {"name": "Acme"}}]}
    detail = {"postingUrl": "https://exemple.fr/1", "jobAd": {"sections": {"a": {"text": "<p>Texte</p>"}}}}
    faux = client({"https://api.smartrecruiters.com/v1/companies/acme/postings": liste,
                   "https://api.smartrecruiters.com/v1/companies/acme/postings/1": detail})

    total, gardees = collecte.smartrecruiters(faux, "acme")

    assert total == 2 and [o["lieu"] for o in gardees] == ["Sophia Antipolis, France"]


def situer(c, n, campus, km, lieu):
    c.execute("UPDATE offres SET localisee_le = ?, campus = ?, distance_km = ?, lieu = ? WHERE url = ?",
              (JOUR, campus, km, lieu, f"https://exemple.fr/{n}"))


def test_monaco_puis_le_secteur_de_nice_passent_avant_le_reste_quel_que_soit_le_contrat(c):
    collecte.enregistrer(c, "ashby:acme", [offre(url=f"https://exemple.fr/{n}") for n in range(4)], JOUR)
    situer(c, 0, "42 Paris", 5, "Paris, France")
    situer(c, 1, "42 Nice", 12, "Sophia Antipolis, France")
    situer(c, 2, "42 Nice", 15, "MONACO, Monaco")
    situer(c, 3, "42 Nice", 300, "Ajaccio, France")
    for n, (note, contrat) in enumerate(((95, "CDI"), (70, "stage"), (60, "stage"), (90, "CDI"))):
        noter_avec(c, n, note, contrat)
    c.execute("UPDATE offres SET a_distance = 1 WHERE url = 'https://exemple.fr/3'")

    envoi = collecte.a_envoyer(c)

    assert [o["lieu"] for o in envoi] == ["MONACO, Monaco", "Sophia Antipolis, France", "Paris, France", "Ajaccio, France"]
    assert "Monaco" in envoi[0]["atouts"] and "secteur de Nice" in envoi[1]["atouts"]
    assert collecte.bonus(envoi[1]["atouts"]) == 0


def test_les_stages_de_fin_d_etudes_passent_apres_tout_le_reste(c):
    base_situee(c, "Antibes, France", "Antibes, France", "Antibes, France", "Antibes, France")
    noter_avec(c, 0, 100, "stage", diplome="Étudiant·e en dernière année d'école d'ingénieur")
    noter_avec(c, 1, 60, "stage", diplome="Bac+3")
    noter_avec(c, 2, 95, "stage")
    noter_avec(c, 3, 90, "CDI", diplome="Bac+5")
    c.execute("UPDATE offres SET intitule = 'Stage de fin d''études - IA' WHERE url = 'https://exemple.fr/2'")

    assert [o["note"] for o in collecte.a_envoyer(c)] == [90, 60, 100, 95]


def test_renoter_garde_la_fiche_l_envoi_et_l_avis_et_ne_change_que_la_note(c):
    base_situee(c, "Antibes, France")
    noter_avec(c, 0, 100, "stage")
    c.execute("UPDATE offres SET envoyee_le = ?, avis = 1", (JOUR,))

    faites = collecte.renoter(c, lambda fiche, url: {"note": 40, "fiable": True, "trous": [], "fiche": fiche,
                                                      "rapprochement": {"ecarts": []}, "url": url}, "2026-12-28")

    assert faites == 1
    note, fiable, notee_le, envoyee_le, avis, resultat_ = c.execute("SELECT note, fiable, notee_le, envoyee_le, avis, resultat FROM offres").fetchone()
    assert (note, fiable, notee_le, envoyee_le, avis) == (40, 1, "2026-12-28", JOUR, 1)
    assert json.loads(resultat_)["fiche"]["contrat"] == "stage"


def test_renoter_laisse_intacte_une_offre_dont_la_nouvelle_note_echoue(c):
    base_situee(c, "Antibes, France")
    noter_avec(c, 0, 77, "stage")

    def casse(fiche, url):
        raise RuntimeError("modèle en panne")

    assert collecte.renoter(c, casse, "2026-12-28") == 0
    assert c.execute("SELECT note, notee_le FROM offres").fetchone() == (77, JOUR)


def test_une_offre_de_monaco_est_envoyee_meme_peu_fiable_avec_la_mention(c):
    collecte.enregistrer(c, "ashby:acme", [offre(url=f"https://exemple.fr/{n}") for n in range(3)], JOUR)
    situer(c, 0, "42 Nice", 15, "MONACO, Monaco")
    situer(c, 1, "42 Nice", 12, "Sophia Antipolis, France")
    situer(c, 2, "42 Nice", 15, "Monaco")
    for n, note in enumerate((100, 100, 40)):
        noter_avec(c, n, note, "CDI")
    c.execute("UPDATE offres SET fiable = 0")

    envoi = collecte.a_envoyer(c)

    assert [o["lieu"] for o in envoi] == ["MONACO, Monaco"]
    assert "note peu fiable" in collecte.message(envoi[0])


def test_recruitee_rend_les_offres_retenues_avec_leur_texte_et_leur_lieu():
    annonce = {"title": "Ingénieur test logiciel H/F", "location": "Valbonne, Provence-Alpes-Côte d'Azur, France",
               "careers_url": "https://acme.recruitee.com/o/test", "company_name": "Acme Tech", "remote": False,
               "published_at": "2026-12-16 17:07:32 UTC", "employment_type_code": "fulltime_permanent",
               "description": "<p>Le poste.</p>", "requirements": "<ul><li>Python</li></ul>"}
    faux = client({"acme.recruitee.com/api/offers": {"offers": [annonce, {**annonce, "title": "VP Europe Accès au marché"}]}})

    total, gardees = collecte.recruitee(faux, "acme")

    assert total == 2 and len(gardees) == 1
    o = gardees[0]
    assert (o["url"], o["entreprise"], o["lieu"], o["publie_le"], o["a_distance"]) == (
        "https://acme.recruitee.com/o/test", "Acme Tech", "Valbonne, Provence-Alpes-Côte d'Azur, France", "2026-12-16", False)
    assert "Le poste." in o["texte"] and "Python" in o["texte"]


def test_recruitee_sans_offres_ne_plante_pas():
    assert collecte.recruitee(client({"vide.recruitee.com/api/offers": {}}), "vide") == (0, [])


@pytest.mark.parametrize("intitule", ["Stagiaire Assistant Développement Commercial H/F", "Business Developer IT",
                                      "Chargé de recrutement IT", "Ingénieur d'affaires informatique", "Sales Engineer Cloud"])
def test_autour_de_nice_un_poste_de_vente_ou_de_recrutement_n_est_pas_de_l_informatique(intitule):
    assert collecte.retenue(intitule, "Valbonne, France") is False
