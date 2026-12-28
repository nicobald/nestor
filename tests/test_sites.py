"""Tests de sites.py : faux réseau, base temporaire.

Lancer : uv run --with pytest python -m pytest tests/
"""

import json

import httpx
import pytest

import collecte
import sites

JOUR = "2026-12-26"
SITE = {"nom": "Acme", "sitemap": "https://acme.exemple/sitemap.xml"}


def page(titre="Internship - Security engineer", description="<p>" + "Surveiller le SOC. " * 20 + "</p>", **fiche):
    donnees = {"@type": "JobPosting", "title": titre, "description": description, "datePosted": "2026-12-03T10:00:00",
               "hiringOrganization": {"name": "Acme SA"}, "employmentType": "INTERN",
               "jobLocation": {"address": {"addressLocality": "Sophia Antipolis", "addressCountry": "FR"}}, **fiche}
    return f'<html><head><script type="application/ld+json">{json.dumps(donnees)}</script></head><body><h1>{titre}</h1></body></html>'


def reseau(pages: dict) -> httpx.Client:
    """`pages` : adresse → texte, ou code d'erreur."""
    appels = []

    def repondre(requete: httpx.Request) -> httpx.Response:
        appels.append(str(requete.url))
        contenu = pages.get(str(requete.url), 404)
        return httpx.Response(contenu) if isinstance(contenu, int) else httpx.Response(200, text=contenu)
    client = httpx.Client(transport=httpx.MockTransport(repondre))
    client.appels = appels
    return client


def plan(*adresses):
    return "<urlset>" + "".join(f"<url><loc>{a}</loc></url>" for a in adresses) + "</urlset>"


A = "https://acme.exemple/job/Sophia/Internship---Security-engineer_R1"
B = "https://acme.exemple/job/Sophia/Senior-Security-Architect_R2"
C = "https://acme.exemple/job/Madrid/Internship---AI-Developer_R3"


@pytest.fixture
def c(tmp_path):
    return collecte.db(tmp_path / "test.db")


def test_l_adresse_devient_des_mots_lisibles():
    assert sites.en_mots(A) == "Internship Security engineer R1"


def test_seules_les_pages_prometteuses_et_jamais_vues_sont_ouvertes():
    client = reseau({SITE["sitemap"]: plan(A, B, C), A: page(), C: page("Internship - AI Developer")})

    total, offres = sites.lire_site(client, SITE, connues={C}, pause=0)

    assert total == 3 and [o["url"] for o in offres] == [A]
    assert client.appels == [SITE["sitemap"], A]          # ni le poste senior, ni l'offre déjà connue


def test_le_filtre_d_adresse_restreint_a_une_ville():
    client = reseau({SITE["sitemap"]: plan(A, C), A: page()})

    _, offres = sites.lire_site(client, {**SITE, "filtre": "/job/(Nice|Sophia)"}, set(), pause=0)

    assert [o["url"] for o in offres] == [A] and C not in client.appels


def test_la_fiche_de_la_page_donne_l_offre_complete():
    offre = sites.en_offre(page(), A, SITE)

    assert offre == {"url": A, "intitule": "Internship - Security engineer", "entreprise": "Acme SA",
                     "lieu": "Sophia Antipolis, FR", "contrat": "INTERN", "publie_le": "2026-12-03", "a_distance": False,
                     "texte": offre["texte"]}
    assert offre["texte"].startswith("Surveiller le SOC.") and "<p>" not in offre["texte"]


def test_une_description_vide_fait_lire_le_texte_de_la_page():
    html = page(description="").replace("<body>", "<body><nav>Menu</nav><main>" + "Type de contrat : stage. " * 12 + "</main>")

    offre = sites.en_offre(html, A, {**SITE, "lieu": "Monaco"})

    assert "Type de contrat : stage." in offre["texte"] and "Menu" not in offre["texte"]


def test_sans_fiche_le_titre_vient_de_la_page_et_le_lieu_du_site():
    offre = sites.en_offre("<html><body><h1>Stagiaire <b>cybersécurité</b></h1><p>Texte.</p></body></html>", A,
                           {**SITE, "lieu": "Monaco"})

    assert (offre["intitule"], offre["lieu"], offre["entreprise"]) == ("Stagiaire cybersécurité", "Monaco", "Acme")
    assert sites.en_offre("<html><body></body></html>", A, SITE) is None


def test_les_mots_du_site_remplacent_le_tri_par_intitule_mais_pas_l_exclusion():
    reseau_it = "https://mc.exemple/offres/123-ingenieur-reseau-junior"
    chef = "https://mc.exemple/offres/124-directeur-informatique"
    site = {"nom": "Monaco", "sitemap": "https://mc.exemple/sitemap.xml", "mots": "informati|reseau"}

    assert sites.convient(reseau_it, site) and not sites.convient(chef, site)
    assert not sites.convient("https://mc.exemple/offres/125-serveur-restaurant", site)


def test_un_429_arrete_la_lecture_du_site_sans_perdre_ce_qui_est_lu():
    a2 = A.replace("R1", "R9")
    client = reseau({SITE["sitemap"]: plan(A, a2, C), A: page(), a2: 429, C: page("Internship - AI Developer")})

    _, offres = sites.lire_site(client, SITE, set(), pause=0)

    assert [o["url"] for o in offres] == [A] and C not in client.appels


def test_une_page_en_erreur_est_sautee():
    client = reseau({SITE["sitemap"]: plan(A, C), A: 500, C: page("Internship - AI Developer")})

    assert [o["url"] for o in sites.lire_site(client, SITE, set(), pause=0)[1]] == [C]


def test_collecter_enregistre_puis_ne_rouvre_plus_les_pages_connues(c):
    client = reseau({SITE["sitemap"]: plan(A), A: page()})

    premier = sites.collecter(c, [SITE], client, JOUR, pause=0)
    second = sites.collecter(c, [SITE], client, JOUR, pause=0)

    assert (premier[0]["source"], premier[0]["nouvelles"], second[0]["nouvelles"]) == ("site:Acme", 1, 0)
    assert client.appels.count(A) == 1
    assert c.execute("SELECT entreprise, lieu FROM offres").fetchone() == ("Acme SA", "Sophia Antipolis, FR")


def test_un_plan_de_site_en_panne_est_signale_sans_arreter_les_autres(c):
    autre = {"nom": "Autre", "sitemap": "https://autre.exemple/sitemap.xml"}
    client = reseau({SITE["sitemap"]: 503, autre["sitemap"]: plan()})

    bilan = sites.collecter(c, [SITE, autre], client, JOUR, pause=0)

    assert "HTTP 503" in bilan[0]["erreur"] and bilan[1]["erreur"] == ""


def test_un_site_mal_declare_est_refuse(tmp_path):
    fichier = tmp_path / "sources.toml"
    fichier.write_text('[[sites]]\nnom = "X"\nsitemap = "http://x.exemple/sitemap.xml"\n', encoding="utf-8")

    with pytest.raises(ValueError, match="site invalide"):
        sites.charger_sites(fichier)


def test_le_sauf_du_site_ecarte_une_adresse_meme_si_ses_mots_conviennent():
    site = {"nom": "Monaco", "sitemap": "https://mc.exemple/s.xml", "mots": "reseau", "sauf": "confirme"}

    assert sites.convient("https://mc.exemple/o/1-ingenieur-reseau-junior", site)
    assert not sites.convient("https://mc.exemple/o/2-ingenieur-reseau-confirme", site)


def test_les_sites_declares_dans_le_projet_sont_valides():
    assert {s["nom"] for s in sites.charger_sites()} >= {"Amadeus", "Monaco"}


# --- Flux RSS ----------------------------------------------------------------

FLUX = {"nom": "annonces", "rss": "https://annonces.exemple/rss", "pays": "Suisse", "villes": ["Zürich", "Lausanne"]}


def flux_rss(*annonces):
    return "<rss><channel>" + "".join(
        f"<item><title><![CDATA[{t}]]></title><link>{l}?utm_source=rss&amp;utm_medium=x</link>"
        f"<pubDate>Tue, 22 Dec 2026 08:22:40 GMT</pubDate><description><![CDATA[{d}]]></description></item>"
        for t, l, d in annonces) + "</channel></rss>"


JUNIOR = ("Junior AI Engineer (80-100%) @ Acme AG [CHF 90'000 - 110'000]", "https://annonces.exemple/jobs/1",
          "<p>Wir suchen dich in Lausanne.</p><ul><li>Python</li></ul>")
SENIOR = ("Senior Security Architect @ Acme AG [CHF 150'000]", "https://annonces.exemple/jobs/2", "<p>Zürich</p>")


def test_une_annonce_du_flux_est_decoupee_en_intitule_entreprise_salaire_et_ville():
    offre = sites.articles(flux_rss(JUNIOR), FLUX)[0]

    assert (offre["intitule"], offre["entreprise"], offre["lieu"]) == ("Junior AI Engineer (80-100%)", "Acme AG", "Lausanne, Suisse")
    assert offre["url"] == "https://annonces.exemple/jobs/1" and offre["publie_le"] == "2026-12-22"
    assert offre["texte"].startswith("Salaire annoncé : CHF 90'000 - 110'000") and "- Python" in offre["texte"]


def test_la_ville_du_titre_passe_avant_celle_du_texte():
    assert sites.ville_citee(["Zürich", "Bern"], "AI Engineer - Bern", "Büro in Zürich") == "Bern"
    assert sites.ville_citee(["Zürich"], "AI Engineer", "Rien ici") == ""


def test_le_flux_ne_garde_que_les_annonces_du_domaine_jamais_vues():
    client = reseau({FLUX["rss"]: flux_rss(JUNIOR, SENIOR)})

    total, offres = sites.lire_flux(client, FLUX, set(), pause=0)

    assert total == 2 and [o["intitule"] for o in offres] == ["Junior AI Engineer (80-100%)"]
    assert sites.lire_flux(client, FLUX, {"https://annonces.exemple/jobs/1"}, pause=0)[1] == []


def test_avec_pages_la_page_de_l_offre_complete_l_annonce():
    seul = ("Junior Security Engineer", "https://annonces.exemple/jobs/3", "")
    client = reseau({FLUX["rss"]: flux_rss(seul), "https://annonces.exemple/jobs/3": page("Junior Security Engineer")})

    offre = sites.lire_flux(client, {**FLUX, "pages": True}, set(), pause=0)[1][0]

    assert offre["entreprise"] == "Acme SA" and offre["texte"].startswith("Surveiller le SOC.")
    assert offre["url"] == "https://annonces.exemple/jobs/3"


def test_collecter_flux_enregistre_sous_le_nom_du_flux(c):
    client = reseau({FLUX["rss"]: flux_rss(JUNIOR)})

    bilan = sites.collecter_flux(c, [FLUX], client, JOUR, pause=0)

    assert (bilan[0]["source"], bilan[0]["nouvelles"]) == ("flux:annonces", 1)


def test_une_adresse_accentuee_est_decodee():
    assert sites.en_mots("https://x.exemple/job/alternance-s%C3%A9curit%C3%A9_R1") == "alternance sécurité R1"


@pytest.mark.parametrize("fiche", [{"jobLocation": "Nice"}, {"title": ["Stage IA"]}, {"jobLocation": {"address": None}},
                                   {"jobLocation": {"address": {"addressLocality": ["Nice"]}}}, {"description": 3}])
def test_une_fiche_aux_types_inattendus_ne_fait_pas_tomber_la_lecture(fiche):
    offre = sites.en_offre(page(**fiche), A, SITE)

    assert offre["intitule"] and "None" not in offre["lieu"]


def test_un_bloc_de_donnees_qui_n_est_pas_une_fiche_est_ignore():
    assert sites.fiche_de('<script type="application/ld+json">"texte"</script>') == {}


def test_une_erreur_imprevue_dans_un_site_est_portee_au_bilan_sans_arreter_les_autres(c, monkeypatch):
    autre = {"nom": "Autre", "sitemap": "https://autre.exemple/sitemap.xml"}
    client = reseau({SITE["sitemap"]: plan(A), A: page(), autre["sitemap"]: plan()})
    def casse(*a, **k):
        raise TypeError("imprévu")
    monkeypatch.setattr(collecte, "enregistrer", casse)

    bilan = sites.collecter(c, [SITE, autre], client, JOUR, pause=0)

    assert "TypeError" in bilan[0]["erreur"] and len(bilan) == 2


@pytest.mark.parametrize("adresse, site", [
    ("https://careers.sbmoffshore.com/job/Monaco-IT-Support-Specialist/1379894157/", {}),
    ("https://jobs.atos.net/job/Valbonne-D%C3%A9veloppeur-JavaAngular-FH/1370202333/", {}),
    ("https://careers.synopsys.com/job/biot/agentic-ai-for-embedded-software-engineering-internship/44408/104600031792", {}),
    ("https://monaco-telecom.mc/carrieres/technicien-reseau/", {"lieu": "Monaco"})])
def test_une_adresse_qui_finit_par_un_numero_ou_sans_ville_est_quand_meme_comprise(adresse, site):
    assert sites.convient(adresse, site) is True


@pytest.mark.parametrize("adresse, site", [
    ("https://careers.sbmoffshore.com/job/Monaco-Sales-Manager-FPSO/1376348957/", {}),
    ("https://careers.sbmoffshore.com/job/Monaco-Apprentice-Accountant-Officer/1373303257/", {}),
    ("https://monaco-telecom.mc/carrieres/conseiller-sav/", {"lieu": "Monaco"}),
    ("https://jobs.atos.net/job/Lyon-D%C3%A9veloppeur-Java-FH/1370202333/", {})])
def test_hors_informatique_ou_hors_zone_l_adresse_reste_ecartee(adresse, site):
    assert sites.convient(adresse, site) is False


def test_en_mots_prend_le_dernier_morceau_qui_porte_des_lettres():
    assert sites.en_mots("https://x.fr/job/Monaco-IT-Support-Specialist/1379894157/") == "Monaco IT Support Specialist"


def test_sans_fiche_ni_lieu_declare_la_ville_vient_de_l_adresse_retenue_par_le_filtre():
    page = "<html><h1>Développeur Java/Angular F/H</h1><p>" + "Le poste. " * 40 + "</p></html>"
    site = {"nom": "Atos", "filtre": "/job/(Valbonne|Sophia|Nice)"}

    offre = sites.en_offre(page, "https://jobs.exemple/job/Valbonne-D%C3%A9veloppeur-JavaAngular-FH/1370202333/", site)

    assert offre["lieu"] == "Valbonne" and offre["intitule"] == "Développeur Java/Angular F/H"


def test_sans_groupe_dans_le_filtre_le_lieu_reste_vide():
    page = "<html><h1>Développeur</h1></html>"

    assert sites.en_offre(page, "https://x.exemple/job/dev/1/", {"nom": "X", "filtre": "/job/"})["lieu"] == ""
